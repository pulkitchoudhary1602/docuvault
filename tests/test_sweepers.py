"""Sweeper tests. SKIP LOCKED needs a real Postgres."""

import logging
import threading
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from kombu.exceptions import OperationalError as BrokerError
from sqlalchemy import select, text
from sqlalchemy.orm import sessionmaker

from app.core.config import settings
from app.models import Document, DocumentShare, User, WebhookDelivery, WebhookEndpoint
from app.services.cache import version_key
from app.tasks import documents, sweepers, webhooks
from app.tasks.celery_app import celery_app
from app.tasks.documents import process_document
from app.tasks.sweepers import (
    claim_deliveries,
    claim_documents,
    sweep_audit_events,
    sweep_old_webhook_deliveries,
    sweep_stuck_documents,
    sweep_webhook_deliveries,
)
from app.tasks.webhooks import claim_delivery, deliver_webhook

postgres = pytest.mark.postgres


@pytest.fixture
def db_sessionmaker(postgres_engine):
    with postgres_engine.begin() as connection:
        connection.execute(text("TRUNCATE users CASCADE"))
    return sessionmaker(bind=postgres_engine)


@pytest.fixture
def services(monkeypatch, db_sessionmaker, redis_client, bus):
    for module in (sweepers, documents, webhooks):
        monkeypatch.setattr(module, "SessionLocal", db_sessionmaker)
    monkeypatch.setattr(documents, "get_redis", lambda: redis_client)
    monkeypatch.setattr(documents, "get_event_bus", lambda: bus)


class Queue:
    """Replaces a task's delay(). Add ids to errors to make queueing them fail."""

    def __init__(self):
        self.calls = []
        self.errors = {}

    def __call__(self, id, *args):
        if uuid.UUID(id) in self.errors:
            raise self.errors[uuid.UUID(id)]
        self.calls.append((uuid.UUID(id), *args))

    @property
    def ids(self):
        return [call[0] for call in self.calls]


@pytest.fixture
def delivery_queue(monkeypatch, services):
    queue = Queue()
    monkeypatch.setattr(deliver_webhook, "delay", queue)
    return queue


@pytest.fixture
def document_queue(monkeypatch, services):
    queue = Queue()
    monkeypatch.setattr(process_document, "delay", queue)
    return queue


def ago(seconds):
    return datetime.now(timezone.utc) - timedelta(seconds=seconds)


def with_times(values):
    """Turn numbers of seconds ago into times, for the columns that end in _at.

    The tests can't do that in parametrize(), which runs long before the test.
    """
    return {
        name: ago(value) if name.endswith("_at") and value is not None else value
        for name, value in values.items()
    }


@pytest.fixture
def owner_id(db_sessionmaker):
    id = uuid.uuid4()
    with db_sessionmaker.begin() as db:
        db.add(User(id=id, email=f"{id}@example.com", password_hash="x"))
    return id


@pytest.fixture
def add_delivery(db_sessionmaker, owner_id):
    """Add a delivery. By default, it's lost."""

    def add(active=True, **values):
        id = uuid.uuid4()
        with db_sessionmaker.begin() as db:
            endpoint = WebhookEndpoint(
                id=uuid.uuid4(),
                owner_id=owner_id,
                url="https://hooks.example.com/",
                secret="whsec_test",
                events=[],
                is_active=active,
            )
            db.add(endpoint)
            db.flush()
            values = with_times({"created_at": 130, **values})
            db.add(
                WebhookDelivery(
                    id=id,
                    endpoint_id=endpoint.id,
                    event_id=uuid.uuid4(),
                    event_type="webhook.test",
                    payload={},
                    **values,
                )
            )
        return id

    return add


@pytest.fixture
def add_document(db_sessionmaker, owner_id):
    """Add a document. By default, it's stuck."""

    def add(**values):
        id = uuid.uuid4()
        values = with_times({"created_at": 1000, "updated_at": 910, "started_at": 910, **values})
        with db_sessionmaker.begin() as db:
            db.add(
                Document(
                    id=id,
                    owner_id=owner_id,
                    filename="file.txt",
                    content_type="text/plain",
                    size_bytes=1,
                    storage_key=str(id),
                    **values,
                )
            )
        return id

    return add


@pytest.fixture
def load(db_sessionmaker):
    def get(model, id):
        with db_sessionmaker() as db:
            return db.get(model, id)

    return get


def run_twice_at_once(task):
    """Run the task in two threads, with a session each."""
    barrier, errors = threading.Barrier(2), []

    def run():
        try:
            barrier.wait(5)
            task()
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []


# --- Webhook deliveries ---


@postgres
@pytest.mark.parametrize(
    "values",
    [
        {"next_attempt_at": None},
        {"created_at": 90000, "next_attempt_at": 400, "attempt_count": 2},
    ],
    ids=["never sent", "overdue"],
)
def test_lost_delivery_is_queued_once(add_delivery, delivery_queue, load, values):
    id = add_delivery(**values)

    sweep_webhook_deliveries()
    sweep_webhook_deliveries()

    assert delivery_queue.ids == [id]
    delivery = load(WebhookDelivery, id)
    assert delivery.status == "pending"
    assert 290 < -(ago(0) - delivery.next_attempt_at).total_seconds() <= 300


@postgres
def test_concurrent_delivery_sweepers(add_delivery, delivery_queue):
    ids = [add_delivery() for _ in range(20)]

    run_twice_at_once(sweep_webhook_deliveries)

    assert sorted(delivery_queue.ids) == sorted(ids)


@postgres
def test_delivery_claims_skip_locked_rows(add_delivery, db_sessionmaker, monkeypatch):
    """The second claim gets other rows, without waiting for the first to commit."""
    ids = {add_delivery() for _ in range(3)}
    monkeypatch.setattr(settings, "SWEEPER_BATCH_SIZE", 2)
    with db_sessionmaker() as first, db_sessionmaker() as second:
        second.execute(text("SET lock_timeout = '2s'"))
        a = claim_deliveries(first, ago(-300)).queue
        b = claim_deliveries(second, ago(-300)).queue
        first.commit()
        second.commit()
        assert claim_deliveries(first, ago(-300)).queue == []

    assert (len(a), len(b)) == (2, 1)
    assert {*a, *b} == ids


@postgres
@pytest.mark.parametrize(
    "values",
    [
        {"created_at": 60},
        {"created_at": 90000, "next_attempt_at": -3600},
        {"created_at": 90000, "next_attempt_at": 200},
        {"status": "success"},
        {"status": "failed", "next_attempt_at": 1000},
        {"active": False, "next_attempt_at": -3600},
    ],
    ids=["new", "retry later", "just due", "delivered", "failed", "inactive, later"],
)
def test_other_deliveries_are_untouched(add_delivery, delivery_queue, load, values):
    id = add_delivery(**values)
    before = load(WebhookDelivery, id)

    sweep_webhook_deliveries()

    after = load(WebhookDelivery, id)
    assert delivery_queue.calls == []
    assert (after.status, after.next_attempt_at, after.last_error) == (
        before.status, before.next_attempt_at, None,
    )


@postgres
@pytest.mark.parametrize(
    ("values", "error"),
    [
        ({"active": False}, "endpoint inactive"),
        ({"attempt_count": 6, "next_attempt_at": 400}, "attempt limit reached"),
    ],
)
def test_hopeless_delivery_fails(add_delivery, delivery_queue, load, values, error):
    id = add_delivery(**values)

    sweep_webhook_deliveries()

    delivery = load(WebhookDelivery, id)
    assert (delivery.status, delivery.last_error) == ("failed", error)
    assert delivery.next_attempt_at is None
    assert delivery_queue.calls == []


@postgres
def test_swept_delivery_is_accepted_by_the_worker_once(add_delivery, delivery_queue):
    id = add_delivery()
    sweep_webhook_deliveries()
    [(_, lease)] = delivery_queue.calls
    lease = datetime.fromisoformat(lease)

    # A task from before the sweep, which turns up after all
    assert claim_delivery(id) is None
    # A task from an earlier sweep
    assert claim_delivery(id, lease - timedelta(seconds=1)) is None
    assert claim_delivery(id, lease).number == 1
    assert claim_delivery(id, lease) is None


@postgres
def test_swept_delivery_is_sent(add_delivery, delivery_queue, load, monkeypatch):
    id = add_delivery()
    sweep_webhook_deliveries()
    [(_, lease)] = delivery_queue.calls
    monkeypatch.setattr(
        webhooks, "send", lambda *args: webhooks.Outcome(success=True, status_code=200)
    )

    deliver_webhook(str(id), lease)

    assert load(WebhookDelivery, id).status == "success"


@postgres
def test_bad_delivery_does_not_stop_the_batch(add_delivery, delivery_queue, caplog):
    ids = [add_delivery(created_at=500 - n) for n in range(3)]
    delivery_queue.errors[ids[1]] = RuntimeError("bad row")
    caplog.set_level(logging.INFO)

    sweep_webhook_deliveries()

    assert delivery_queue.ids == [ids[0], ids[2]]
    assert f"Delivery {ids[1]} failed" in caplog.text
    assert "claimed 3, queued 2, failed 0" in caplog.text


@postgres
def test_sweep_stops_when_the_task_queue_is_down(add_delivery, delivery_queue):
    ids = [add_delivery(created_at=500 - n) for n in range(3)]
    delivery_queue.errors[ids[1]] = BrokerError("down")

    sweep_webhook_deliveries()

    assert delivery_queue.ids == [ids[0]]


@postgres
def test_batch_size(add_delivery, delivery_queue, monkeypatch):
    ids = [add_delivery(created_at=500 - n) for n in range(3)]
    monkeypatch.setattr(settings, "SWEEPER_BATCH_SIZE", 2)

    sweep_webhook_deliveries()
    assert delivery_queue.ids == ids[:2]  # the oldest first
    sweep_webhook_deliveries()
    assert delivery_queue.ids == ids


# --- Documents ---


@postgres
def test_stuck_document_is_queued_once(add_document, document_queue, load, bus):
    id = add_document(requeue_count=1)

    sweep_stuck_documents()
    sweep_stuck_documents()

    assert document_queue.ids == [id]
    document = load(Document, id)
    assert (document.status, document.requeue_count) == ("processing", 2)
    assert document.updated_at > ago(60)
    assert bus.published == []


@postgres
def test_concurrent_document_sweepers(add_document, document_queue, load, bus):
    ids = [add_document() for _ in range(10)]
    expired = add_document(requeue_count=3)

    run_twice_at_once(sweep_stuck_documents)

    assert sorted(document_queue.ids) == sorted(ids)
    assert all(load(Document, id).requeue_count == 1 for id in ids)
    assert load(Document, expired).status == "failed"
    assert len(bus.published) == 1


@postgres
def test_document_claims_skip_locked_rows(add_document, db_sessionmaker):
    id = add_document()
    with db_sessionmaker() as first, db_sessionmaker() as second:
        second.execute(text("SET lock_timeout = '2s'"))
        assert claim_documents(first).queue == [id]
        assert claim_documents(second).queue == []


@postgres
@pytest.mark.parametrize(
    "values",
    [{"requeue_count": 3}, {"created_at": 3700}],
    ids=["too many requeues", "too old"],
)
def test_document_times_out(
    add_document, document_queue, load, bus, redis_client, owner_id, db_sessionmaker,
    queued_webhooks, values,
):
    id, grantee_id = add_document(**values), uuid.uuid4()
    with db_sessionmaker.begin() as db:
        db.add(User(id=grantee_id, email="bob@example.com", password_hash="x"))
        db.flush()
        db.add(DocumentShare(document_id=id, user_id=grantee_id, permission="view"))
        db.add(
            WebhookEndpoint(
                owner_id=owner_id,
                url="https://hooks.example.com/",
                secret="whsec_test",
                events=["document.processed"],
            )
        )

    sweep_stuck_documents()
    sweep_stuck_documents()

    document = load(Document, id)
    assert (document.status, document.error_message) == (
        "failed", "processing timed out",
    )
    assert document_queue.calls == []
    assert [user_id for user_id, _ in bus.published] == [owner_id, grantee_id]
    event = bus.published[0][1]
    assert event["type"] == "document.processed"
    assert event["data"]["status"] == "failed"
    assert event["data"]["error_message"] == "processing timed out"
    with db_sessionmaker() as db:
        [delivery] = db.scalars(select(WebhookDelivery)).all()
    assert queued_webhooks == [str(delivery.id)]
    assert redis_client.get(version_key(owner_id)) == "1"
    assert redis_client.get(version_key(grantee_id)) == "1"


@postgres
@pytest.mark.parametrize(
    "values",
    [
        {"created_at": 9000, "updated_at": 5000, "started_at": 800},
        {"created_at": 9000, "updated_at": 1700, "started_at": None},
        {"status": "ready"},
        {"status": "failed"},
    ],
    ids=["recently started", "waiting", "ready", "failed"],
)
def test_other_documents_are_untouched(
    add_document, document_queue, load, bus, values
):
    id = add_document(**values)
    before = load(Document, id)

    sweep_stuck_documents()

    after = load(Document, id)
    assert document_queue.calls == bus.published == []
    assert (after.status, after.updated_at) == (before.status, before.updated_at)


@postgres
def test_bad_document_does_not_stop_the_batch(
    add_document, document_queue, load, monkeypatch, caplog
):
    queue_ids = [add_document(updated_at=1000 - n) for n in range(2)]
    fail_ids = [
        add_document(requeue_count=3, updated_at=1000 - n) for n in range(2)
    ]
    document_queue.errors[queue_ids[0]] = RuntimeError("bad row")
    original = sweepers.mark_failed

    def mark_failed(id, message):
        if id == str(fail_ids[0]):
            raise RuntimeError("bad row")
        original(id, message)

    monkeypatch.setattr(sweepers, "mark_failed", mark_failed)
    caplog.set_level(logging.INFO)

    sweep_stuck_documents()

    assert document_queue.ids == [queue_ids[1]]
    assert load(Document, fail_ids[0]).status == "processing"
    assert load(Document, fail_ids[1]).status == "failed"
    assert "claimed 4, queued 1, failed 1" in caplog.text


@postgres
def test_document_that_never_started_is_queued(add_document, document_queue, load):
    id = add_document(created_at=90000, updated_at=1810, started_at=None)

    sweep_stuck_documents()
    sweep_stuck_documents()

    assert document_queue.ids == [id]
    document = load(Document, id)
    assert (document.status, document.requeue_count) == ("processing", 1)


@postgres
def test_document_fails_after_waiting_too_often(add_document, document_queue, load):
    id = add_document(updated_at=1810, started_at=None, requeue_count=3)

    sweep_stuck_documents()

    assert document_queue.calls == []
    assert load(Document, id).status == "failed"


@postgres
def test_swept_document_can_be_claimed_once(add_document, document_queue):
    id = add_document()
    sweep_stuck_documents()

    assert documents.claim_document(id) is not None
    assert documents.claim_document(id) is None


@postgres
def test_concurrent_claims(add_document, services):
    id = add_document(started_at=None)
    jobs = []

    run_twice_at_once(lambda: jobs.append(documents.claim_document(id)))

    assert len([job for job in jobs if job is not None]) == 1


@postgres
def test_upload_while_the_queue_is_down_recovers(
    client, storage, services, monkeypatch, db_sessionmaker, load
):
    credentials = ("queue@example.com", "correct-password")
    client.post("/auth/register", json=dict(zip(("email", "password"), credentials)))
    login = client.post("/auth/login", data=dict(zip(("username", "password"), credentials)))
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    queue = Queue()
    monkeypatch.setattr(process_document, "delay", lambda id: 1 / 0)
    files = {"file": ("a.txt", b"hello", "text/plain")}
    response = client.post("/documents", headers=headers, files=files)
    assert (response.status_code, response.json()["status"]) == (201, "processing")
    id = uuid.UUID(response.json()["id"])

    monkeypatch.setattr(process_document, "delay", queue)
    sweep_stuck_documents()
    assert queue.calls == []
    with db_sessionmaker.begin() as db:
        db.get(Document, id).updated_at = ago(1810)
    sweep_stuck_documents()
    assert queue.ids == [id]

    monkeypatch.setattr(documents, "get_storage", lambda: storage)
    process_document(str(id))
    assert load(Document, id).status == "ready"


@postgres
def test_too_much_text_on_a_page_is_permanent(
    add_document, services, storage, load, monkeypatch
):
    monkeypatch.setattr(settings, "TXT_PAGE_CHARS", 5_000_000)
    monkeypatch.setattr(documents, "get_storage", lambda: storage)
    monkeypatch.setattr(process_document, "retry", lambda **_: pytest.fail("retried"))
    id = add_document(started_at=None)
    storage.files[str(id)] = " ".join(f"word{n:07d}" for n in range(150_000)).encode()

    process_document(str(id))

    document = load(Document, id)
    assert document.status == "failed"
    assert document.error_message == "A page contains too much text to be searchable"


# --- Old webhook deliveries ---


@postgres
@pytest.mark.parametrize("days", [30, 0])
def test_old_deliveries_are_deleted(add_delivery, services, load, monkeypatch, days):
    monkeypatch.setattr(settings, "WEBHOOK_DELIVERY_RETENTION_DAYS", days)
    monkeypatch.setattr(settings, "SWEEPER_BATCH_SIZE", 1)
    day = 24 * 3600
    old = [add_delivery(created_at=31 * day, status=s) for s in ("success", "failed")]
    kept = [
        add_delivery(created_at=29 * day, status="success"),
        add_delivery(created_at=31 * day, status="pending"),
    ]

    sweep_old_webhook_deliveries()

    assert [load(WebhookDelivery, id) is None for id in old] == [days > 0] * 2
    assert all(load(WebhookDelivery, id) for id in kept)


# --- Beat (doesn't need Postgres) ---


def test_beat_schedule():
    assert "app.tasks.sweepers" in celery_app.conf.include
    entries = celery_app.conf.beat_schedule.values()
    assert {entry["task"] for entry in entries} == {
        sweep_webhook_deliveries.name,
        sweep_stuck_documents.name,
        sweep_audit_events.name,
        sweep_old_webhook_deliveries.name,
    }
    for entry in entries:
        assert entry["schedule"] == settings.SWEEPER_INTERVAL_SECONDS
        assert entry["options"]["expires"] == settings.SWEEPER_INTERVAL_SECONDS
