import uuid

import pytest
from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import func, select

from app.core.config import settings
from app.models import Document, DocumentPage, DocumentShare, User
from app.services.extraction import PDF, TXT
from app.tasks import documents as tasks
from app.tasks.documents import process_document
from tests.test_extraction import make_pdf


@pytest.fixture(autouse=True)
def use_test_services(monkeypatch, db_sessionmaker, storage, redis_client, bus):
    monkeypatch.setattr(tasks, "SessionLocal", db_sessionmaker)
    monkeypatch.setattr(tasks, "get_storage", lambda: storage)
    monkeypatch.setattr(tasks, "get_redis", lambda: redis_client)
    monkeypatch.setattr(tasks, "get_event_bus", lambda: bus)


@pytest.fixture
def add_document(db_sessionmaker, storage):
    def add(data, content_type=TXT):
        document_id = uuid.uuid4()
        storage.files[str(document_id)] = data
        with db_sessionmaker.begin() as db:
            db.add(
                Document(
                    id=document_id,
                    owner=User(email=f"{document_id}@example.com", password_hash="x"),
                    filename="file",
                    content_type=content_type,
                    size_bytes=len(data),
                    storage_key=str(document_id),
                )
            )
        return document_id

    return add


@pytest.fixture
def get_document(db_sessionmaker):
    def get(document_id):
        with db_sessionmaker() as db:
            return db.get(Document, document_id)

    return get


@pytest.fixture
def get_pages(db_sessionmaker):
    def get(document_id):
        with db_sessionmaker() as db:
            rows = db.scalars(
                select(DocumentPage)
                .where(DocumentPage.document_id == document_id)
                .order_by(DocumentPage.page_number)
            )
            return [(row.page_number, row.content) for row in rows]

    return get


def break_download(monkeypatch, storage, error, failures=100):
    """Make the first downloads fail. Returns a list that grows with each attempt."""
    original, attempts = storage.download, []

    def download(key):
        attempts.append(key)
        if len(attempts) <= failures:
            raise error
        return original(key)

    monkeypatch.setattr(storage, "download", download)
    return attempts


def test_success(add_document, get_document, get_pages):
    document_id = add_document(b"hello")

    process_document(str(document_id))

    document = get_document(document_id)
    assert document.status == "ready"
    assert document.page_count == 1
    assert document.error_message is None
    assert get_pages(document_id) == [(1, "hello")]


def test_blank_pdf_pages_are_skipped(add_document, get_document, get_pages):
    document_id = add_document(make_pdf("first", "", "third"), PDF)

    process_document(str(document_id))

    assert get_document(document_id).page_count == 3
    assert get_pages(document_id) == [(1, "first"), (3, "third")]


def test_corrupt_file(add_document, get_document, get_pages):
    document_id = add_document(b"not a pdf", PDF)

    process_document(str(document_id))

    document = get_document(document_id)
    assert document.status == "failed"
    assert "corrupt" in document.error_message
    assert get_pages(document_id) == []


def test_running_twice_does_nothing_the_second_time(
    add_document, get_pages, monkeypatch, storage
):
    document_id = add_document(b"hello")
    attempts = break_download(monkeypatch, storage, ConnectionError(), failures=0)

    process_document(str(document_id))
    process_document(str(document_id))

    assert len(attempts) == 1
    assert get_pages(document_id) == [(1, "hello")]


def test_reprocessing_replaces_old_pages(
    add_document, get_document, get_pages, db_sessionmaker, monkeypatch
):
    document_id = add_document(b"x" * 20)
    monkeypatch.setattr(settings, "TXT_PAGE_CHARS", 10)
    process_document(str(document_id))
    assert len(get_pages(document_id)) == 2
    with db_sessionmaker.begin() as db:
        document = db.get(Document, document_id)
        document.status = "failed"
        document.error_message = "old error"

    monkeypatch.setattr(settings, "TXT_PAGE_CHARS", 100)
    process_document(str(document_id))

    assert get_pages(document_id) == [(1, "x" * 20)]
    document = get_document(document_id)
    assert (document.status, document.error_message) == ("ready", None)


def test_missing_document(db_sessionmaker):
    process_document(str(uuid.uuid4()))

    with db_sessionmaker() as db:
        assert db.scalar(select(func.count()).select_from(DocumentPage)) == 0


# .apply() runs the task immediately, retries included, without waiting or Redis.
def test_transient_error_is_retried(add_document, get_document, monkeypatch, storage):
    document_id = add_document(b"hello")
    attempts = break_download(monkeypatch, storage, ConnectionError(), failures=3)

    process_document.apply(args=[str(document_id)])

    assert len(attempts) == 4
    assert get_document(document_id).status == "ready"


def test_transient_error_fails_after_three_retries(
    add_document, get_document, monkeypatch, storage
):
    document_id = add_document(b"hello")
    attempts = break_download(monkeypatch, storage, ConnectionError())

    process_document.apply(args=[str(document_id)])

    assert len(attempts) == 4
    document = get_document(document_id)
    assert document.status == "failed"
    assert document.error_message == "Storage or database unavailable"


def test_unexpected_error_marks_document_failed(
    add_document, get_document, monkeypatch, storage
):
    document_id = add_document(b"hello")
    break_download(monkeypatch, storage, RuntimeError("bug"))

    with pytest.raises(RuntimeError):
        process_document(str(document_id))

    assert get_document(document_id).status == "failed"


@pytest.mark.parametrize(
    ("data", "status"), [(b"hello", "ready"), (b" ", "failed")]
)
def test_finishing_invalidates_cached_searches(
    add_document, get_document, db_sessionmaker, redis_client, data, status
):
    document_id = add_document(data)
    with db_sessionmaker.begin() as db:
        grantee = User(email="grantee@example.com", password_hash="x")
        db.add(
            DocumentShare(document_id=document_id, user=grantee, permission="view")
        )
        db.flush()
        grantee_id = grantee.id

    process_document(str(document_id))

    document = get_document(document_id)
    assert document.status == status
    assert redis_client.get(f"search_version:{document.owner_id}") == "1"
    assert redis_client.get(f"search_version:{grantee_id}") == "1"


@pytest.mark.parametrize(
    ("data", "status"), [(b"hello", "ready"), (b" ", "failed")]
)
def test_redis_down(add_document, get_document, redis_server, data, status):
    redis_server.connected = False
    document_id = add_document(data)

    process_document(str(document_id))

    assert get_document(document_id).status == status


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (b"hello", {"status": "ready", "page_count": 1, "error_message": None}),
        (
            b" ",
            {
                "status": "failed",
                "page_count": None,
                "error_message": "No text found in the file",
            },
        ),
    ],
)
def test_owner_is_notified_once(add_document, get_document, bus, data, expected):
    document_id = add_document(data)

    process_document(str(document_id))

    [(user_id, event)] = bus.published
    assert user_id == get_document(document_id).owner_id
    assert event["type"] == "document.processed"
    assert event["data"] == {
        "document_id": str(document_id), "filename": "file", **expected,
    }


@pytest.mark.parametrize(("data", "status"), [(b"hello", "ready"), (b" ", "failed")])
def test_event_bus_down(add_document, get_document, bus, monkeypatch, data, status):
    def failing_publish(user_id, message):
        raise ConnectionError("bus is down")

    monkeypatch.setattr(bus, "publish", failing_publish)
    document_id = add_document(data)

    process_document(str(document_id))

    assert get_document(document_id).status == status


def test_time_limit_marks_document_failed(
    add_document, get_document, bus, monkeypatch, storage
):
    document_id = add_document(b"hello")
    break_download(monkeypatch, storage, SoftTimeLimitExceeded())

    process_document(str(document_id))

    document = get_document(document_id)
    assert document.status == "failed"
    assert document.error_message == "Processing took too long"
    assert len(bus.published) == 1
