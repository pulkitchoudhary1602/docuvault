"""The audit log, and the notifications about changes to documents."""

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import event as sqlalchemy_event
from sqlalchemy import select, text
from sqlalchemy.orm import sessionmaker

from app.core.audit_actions import Action
from app.core.config import settings
from app.models import AuditEvent, Document, DocumentLink, DocumentShare, User
from app.services import audit
from app.tasks import documents as tasks
from app.tasks import sweepers
from app.tasks.documents import mark_failed, process_document
from app.tasks.sweepers import delete_audit_events, sweep_audit_events

PASSWORD = "correct-password"


@dataclass
class Person:
    id: uuid.UUID
    email: str
    headers: dict


@pytest.fixture
def people(client):
    def add(name):
        email = f"{name}@example.com"
        client.post("/auth/register", json={"email": email, "password": PASSWORD})
        token = client.post(
            "/auth/login", data={"username": email, "password": PASSWORD}
        ).json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}
        id = client.get("/auth/me", headers=headers).json()["id"]
        return Person(uuid.UUID(id), email, headers)

    return {name: add(name) for name in ("owner", "edit", "view", "none")}


@pytest.fixture
def owner(people):
    return people["owner"]


@pytest.fixture(autouse=True)
def task_services(monkeypatch, request):
    """Let the tasks use the same fakes as the API."""
    if "client" not in request.fixturenames:
        return
    for name, fixture in [
        ("SessionLocal", "db_sessionmaker"),
        ("get_storage", "storage"),
        ("get_redis", "redis_client"),
        ("get_event_bus", "bus"),
    ]:
        value = request.getfixturevalue(fixture)
        if name != "SessionLocal":
            value = (lambda value: lambda: value)(value)
        monkeypatch.setattr(tasks, name, value)


def upload(client, person, name="notes.txt"):
    response = client.post(
        "/documents",
        headers=person.headers,
        files={"file": (name, b"hello", "text/plain")},
    )
    assert response.status_code == 201
    return response.json()["id"]


def share(client, people, id, name, permission):
    return client.post(
        f"/documents/{id}/shares",
        headers=people["owner"].headers,
        json={"email": people[name].email, "permission": permission},
    )


@pytest.fixture
def document_id(client, owner):
    return upload(client, owner)


@pytest.fixture
def shared_id(client, people, document_id):
    """The document, shared with "edit" and "view"."""
    for name in ("edit", "view"):
        assert share(client, people, document_id, name, name).status_code == 201
    return document_id


@pytest.fixture
def rows(db_sessionmaker):
    """Returns a function that reads all rows, oldest first."""

    def read():
        with db_sessionmaker() as db:
            return db.scalars(select(AuditEvent).order_by(AuditEvent.created_at)).all()

    return read


@pytest.fixture
def actions(rows):
    return lambda: [row.action for row in rows()]


# --- What is recorded ---


def test_fields(client, owner, rows):
    response = client.post(
        "/documents",
        headers={**owner.headers, "X-Request-ID": "my-request-1"},
        files={"file": ("notes.txt", b"hello", "text/plain")},
    )

    [row] = rows()
    assert row.owner_id == row.actor_user_id == owner.id
    assert row.actor_email == "owner@example.com"
    assert str(row.document_id) == response.json()["id"]
    assert row.document_filename == "notes.txt"
    assert row.action == "document.uploaded"
    assert row.target_email is None
    assert row.details == {}
    assert row.request_id == "my-request-1"
    assert row.created_at is not None


def test_rename(client, people, shared_id, rows):
    url = f"/documents/{shared_id}"
    headers = people["edit"].headers
    for name in ("plan", "plan.txt"):  # the second one changes nothing
        response = client.patch(url, headers=headers, json={"filename": name})
        assert response.json()["filename"] == "plan.txt"

    [row] = [row for row in rows() if row.action == "document.renamed"]
    assert row.actor_email == "edit@example.com"
    assert row.owner_id == people["owner"].id
    assert row.document_filename == "plan.txt"
    assert row.details == {"old_name": "notes.txt", "new_name": "plan.txt"}


def test_download(client, people, shared_id, rows):
    for name in ("owner", "view"):
        client.get(f"/documents/{shared_id}/download", headers=people[name].headers)
    response = client.get(
        f"/documents/{shared_id}/download", headers=people["none"].headers
    )
    assert response.status_code == 404

    downloads = [row for row in rows() if row.action == "document.downloaded"]
    assert [row.actor_email for row in downloads] == ["owner@example.com", "view@example.com"]


def test_delete(client, owner, document_id, rows):
    assert client.delete(f"/documents/{document_id}", headers=owner.headers).status_code == 204
    assert client.delete(f"/documents/{document_id}", headers=owner.headers).status_code == 404

    [_, row] = rows()
    assert row.action == "document.deleted"
    assert str(row.document_id) == document_id
    assert row.document_filename == "notes.txt"


def test_shares(client, people, document_id, rows):
    owner = people["owner"]
    share(client, people, document_id, "edit", "view")
    share(client, people, document_id, "edit", "view")  # changes nothing
    share(client, people, document_id, "edit", "edit")
    share(client, people, document_id, "view", "view")
    shares_url = f"/documents/{document_id}/shares"
    client.delete(f"{shares_url}/{people['edit'].id}", headers=owner.headers)
    client.delete(f"{shares_url}/{people['edit'].id}", headers=owner.headers)  # 404
    client.delete(f"{shares_url}/{people['view'].id}", headers=people["view"].headers)

    edit, view = "edit@example.com", "view@example.com"
    assert [
        (row.action, row.actor_email, row.target_email, row.details) for row in rows()[1:]
    ] == [
        ("share.added", owner.email, edit, {"permission": "view"}),
        (
            "share.changed", owner.email, edit,
            {"old_permission": "view", "new_permission": "edit"},
        ),
        ("share.added", owner.email, view, {"permission": "view"}),
        ("share.removed", owner.email, edit, {}),
        ("share.left", view, view, {}),
    ]
    assert {row.owner_id for row in rows()} == {owner.id}


def test_sharing_at_the_same_time(client, people, document_id, rows, monkeypatch):
    """Another request adds the same share after we checked that there's none."""
    from app.services import shares

    share(client, people, document_id, "edit", "view")
    real, calls = shares.find_share, []

    def miss_the_first_time(*args):
        calls.append(args)
        return None if len(calls) == 1 else real(*args)

    monkeypatch.setattr(shares, "find_share", miss_the_first_time)

    assert share(client, people, document_id, "edit", "edit").status_code == 200
    assert [row.action for row in rows()[1:]] == ["share.added", "share.changed"]


def test_links(client, people, document_id, rows):
    owner = people["owner"]
    url = f"/documents/{document_id}/link"
    client.delete(url, headers=owner.headers)  # changes nothing
    client.post(f"{url}/regenerate", headers=owner.headers)  # 409
    for _ in range(2):
        client.put(url, headers=owner.headers)
    client.post(f"{url}/regenerate", headers=owner.headers)
    for _ in range(2):
        client.delete(url, headers=owner.headers)

    assert [(row.action, row.actor_email) for row in rows()[1:]] == [
        ("link.enabled", owner.email),
        ("link.regenerated", owner.email),
        ("link.disabled", owner.email),
    ]


def test_link_downloads_are_anonymous(client, people, document_id, rows):
    owner, visitor = people["owner"], people["none"]
    token = client.put(f"/documents/{document_id}/link", headers=owner.headers).json()["token"]
    client.get(f"/public/links/{token}")  # only looking isn't recorded
    client.get(f"/public/links/{token}x/download")  # 404
    response = client.get(
        f"/public/links/{token}/download",
        headers={**visitor.headers, "User-Agent": "SecretBrowser/1.0"},
    )
    assert response.status_code == 200

    *others, row = rows()
    assert [other.action for other in others] == ["document.uploaded", "link.enabled"]
    assert row.action == "link.downloaded"
    assert row.actor_user_id is row.actor_email is row.target_email is None
    assert row.owner_id == owner.id

    activity = client.get("/activity", headers=owner.headers)
    assert activity.json()["items"][0]["actor_email"] is None
    stored = str([
        {column.name: getattr(row, column.name) for column in AuditEvent.__table__.columns}
        for row in rows()
    ])
    for output in (stored, activity.text):
        for secret in (*token.split("."), "testclient", "SecretBrowser"):
            assert secret not in output


def test_processing(client, document_id, rows):
    for _ in range(2):
        process_document(document_id)

    [_, row] = rows()
    assert row.action == "document.processed"
    assert row.actor_user_id is row.actor_email is None
    assert row.details == {
        "page_count": 1, "method": "text", "ocr_pages": 0, "truncated": False,
    }


def test_processing_fails(client, document_id, rows):
    for _ in range(2):
        mark_failed(document_id, "The file is corrupt")

    [_, row] = rows()
    assert row.action == "document.failed"
    assert row.actor_email is None
    assert row.details == {"reason": "The file is corrupt"}


def test_retries_are_recorded_once(client, document_id, rows, storage, monkeypatch):
    def fail(key):
        raise ConnectionError("secret details")

    monkeypatch.setattr(storage, "download", fail)

    process_document.apply(args=[document_id])  # runs the retries too

    [_, row] = rows()
    assert row.action == "document.failed"
    assert row.details == {"reason": "Storage or database unavailable"}


def test_queue_down(client, owner, rows, monkeypatch):
    def fail(id):
        raise ConnectionError

    monkeypatch.setattr(process_document, "delay", fail)
    upload(client, owner)

    assert {row.action for row in rows()} == {"document.uploaded", "document.failed"}


def test_all_actions_are_strings_with_a_prefix():
    assert len(Action) == 14
    assert {action.split(".")[0] for action in Action} == {"document", "share", "link"}


def test_details_never_fail(caplog):
    def broken():
        raise RuntimeError("oops")

    assert audit.build_details(broken) == {}
    assert audit.build_details(["not a dict"]) == {}
    assert audit.build_details(None) == {}
    assert audit.build_details(lambda: {"a": "x\x00y", "n": 1, "none": None}) == {
        "a": "xy", "n": 1, "none": None,
    }
    assert len(audit.build_details({"a": "x" * 9999})["a"]) == 500


# --- Same transaction ---


CHANGES = {
    "rename": ("PATCH", "", {"filename": "new.txt"}),
    "delete": ("DELETE", "", None),
    "share": ("POST", "/shares", {"email": "none@example.com", "permission": "view"}),
    "change share": ("POST", "/shares", {"email": "view@example.com", "permission": "edit"}),
    "remove share": ("DELETE", "/shares/{view}", None),
    "enable link": ("PUT", "/link", None),
    "download": ("GET", "/download", None),
}


@pytest.fixture
def state(db_sessionmaker):
    """Returns a function that reads everything that the changes could change."""

    def read():
        with db_sessionmaker() as db:
            return [
                sorted(map(str, db.execute(select(*columns)).all()))
                for columns in (
                    (Document.id, Document.filename, Document.status),
                    (DocumentShare.user_id, DocumentShare.permission),
                    (DocumentLink.link_id,),
                    (AuditEvent.id,),
                )
            ]

    return read


@pytest.fixture
def make_change(client, people, shared_id):
    def send(name):
        method, path, body = CHANGES[name]
        return client.request(
            method,
            f"/documents/{shared_id}" + path.replace("{view}", str(people["view"].id)),
            headers=people["owner"].headers,
            json=body,
        )

    return send


@pytest.mark.parametrize("name", CHANGES)
def test_no_change_without_its_event(make_change, state, name, monkeypatch):
    def fail(*args):
        raise RuntimeError("audit is broken")

    before = state()
    with monkeypatch.context() as patch:
        patch.setattr(audit, "get_request_id", fail)
        assert make_change(name).status_code == 500
    assert state() == before

    assert make_change(name).status_code < 300
    assert state() != before


@pytest.mark.parametrize("name", CHANGES)
def test_no_event_without_its_change(make_change, state, name, db_sessionmaker):
    before = state()
    flushed = []

    def fail(session):
        session.flush()  # the event reaches the database, but isn't committed
        flushed.append(True)
        raise RuntimeError("commit failed")

    # Saving the request's own session, not the one in state()
    sqlalchemy_event.listen(db_sessionmaker, "before_commit", fail)
    try:
        assert make_change(name).status_code == 500
    finally:
        sqlalchemy_event.remove(db_sessionmaker, "before_commit", fail)

    assert flushed
    assert state() == before


def test_failed_storage_records_nothing(
    client, owner, document_id, actions, storage, monkeypatch
):
    def fail(*args):
        raise ConnectionError

    monkeypatch.setattr(storage, "delete", fail)
    monkeypatch.setattr(storage, "upload", fail)

    response = client.delete(f"/documents/{document_id}", headers=owner.headers)
    assert response.status_code == 500
    response = client.post(
        "/documents",
        headers=owner.headers,
        files={"file": ("x.txt", b"hello", "text/plain")},
    )
    assert response.status_code == 500
    assert actions() == ["document.uploaded"]


def test_task_rolls_back_too(client, document_id, state, monkeypatch):
    def fail():
        raise RuntimeError("audit is broken")

    before = state()
    monkeypatch.setattr(audit, "get_request_id", fail)

    with pytest.raises(RuntimeError):
        mark_failed(document_id, "corrupt")

    assert state() == before


# --- Reading it ---


def get_activity(client, person, path="/activity", **params):
    response = client.get(path, headers=person.headers, params=params)
    assert response.status_code == 200
    return response.json()


def get_actions(client, person, path="/activity", **params):
    return [item["action"] for item in get_activity(client, person, path, **params)["items"]]


def test_response(client, people, document_id):
    share(client, people, document_id, "edit", "view")

    for path in ("/activity", f"/documents/{document_id}/activity"):
        page = get_activity(client, people["owner"], path)
        assert (page["total"], page["limit"], page["offset"]) == (2, 20, 0)
        newest, oldest = page["items"]
        assert oldest["action"] == "document.uploaded"
        assert newest.pop("id") != oldest["id"]
        assert newest.pop("created_at") >= oldest["created_at"]
        assert newest == {
            "action": "share.added",
            "document_id": document_id,
            "filename": "notes.txt",
            "actor_email": "owner@example.com",
            "target_email": "edit@example.com",
            "details": {"permission": "view"},
        }


def test_deleted_document(client, owner, document_id):
    client.delete(f"/documents/{document_id}", headers=owner.headers)

    expected = ["document.deleted", "document.uploaded"]
    assert get_actions(client, owner) == expected
    assert get_actions(client, owner, f"/documents/{document_id}/activity") == expected


def test_old_filenames_stay(client, owner, document_id):
    client.patch(
        f"/documents/{document_id}", headers=owner.headers, json={"filename": "new.txt"}
    )
    items = get_activity(client, owner)["items"]
    assert [item["filename"] for item in items] == ["new.txt", "notes.txt"]


def test_only_for_the_owner(client, people, shared_id):
    url = f"/documents/{shared_id}/activity"

    def check():
        missing = client.get(
            f"/documents/{uuid.uuid4()}/activity", headers=people["owner"].headers
        )
        for name in ("edit", "view", "none"):
            response = client.get(url, headers=people[name].headers)
            assert response.status_code == missing.status_code == 404
            assert response.json() == missing.json()
            assert get_activity(client, people[name])["items"] == []
            assert get_activity(client, people[name], document_id=shared_id)["total"] == 0

    # Even what they did themselves
    client.get(f"/documents/{shared_id}/download", headers=people["view"].headers)
    check()
    client.delete(f"/documents/{shared_id}", headers=people["owner"].headers)
    check()
    for path in (url, "/activity"):
        assert client.get(path).status_code == 401


def test_document_without_events(client, owner, document_id, db_sessionmaker):
    """From before there was an audit log."""
    with db_sessionmaker.begin() as db:
        db.execute(text("DELETE FROM audit_events"))
    assert get_actions(client, owner, f"/documents/{document_id}/activity") == []


def test_filters(client, people, document_id):
    owner = people["owner"]
    other_id = upload(client, owner, "other.txt")
    share(client, people, document_id, "edit", "view")
    client.put(f"/documents/{other_id}/link", headers=owner.headers)

    assert get_actions(client, owner, document_id=document_id) == [
        "share.added", "document.uploaded",
    ]
    assert get_actions(client, owner, action="share.added") == ["share.added"]
    assert get_actions(client, owner, action=["link.enabled", "document.uploaded"]) == [
        "link.enabled", "document.uploaded", "document.uploaded",
    ]
    assert get_actions(
        client, owner, f"/documents/{other_id}/activity", action="document.uploaded"
    ) == ["document.uploaded"]
    # The path wins.
    assert get_actions(
        client, owner, f"/documents/{other_id}/activity", document_id=document_id
    ) == ["link.enabled", "document.uploaded"]


def test_time_filters(client, owner, document_id, db_sessionmaker):
    def set_time(time):
        with db_sessionmaker.begin() as db:
            db.scalars(select(AuditEvent)).one().created_at = time

    time = datetime(2026, 1, 31, 12, tzinfo=timezone.utc)
    set_time(time)
    count = lambda **params: len(get_actions(client, owner, **params))  # noqa: E731
    assert count(since="2026-01-31T12:00:00Z") == 1
    assert count(since="2026-01-31T14:00:00+02:00") == 1
    assert count(since="2026-01-31T12:00:01Z") == 0
    assert count(until="2026-01-31T12:00:00Z") == 0
    assert count(until="2026-01-31T12:00:01Z") == 1
    assert count(since="2026-01-31T11:00:00Z", until="2026-01-31T13:00:00Z") == 1


def test_pages(client, owner):
    ids = [upload(client, owner, f"{n}.txt") for n in range(3)]

    first = get_activity(client, owner, limit=2)
    second = get_activity(client, owner, limit=2, offset=2)

    assert first["total"] == second["total"] == 3
    items = first["items"] + second["items"]
    assert [item["document_id"] for item in items] == ids[::-1]


@pytest.mark.parametrize(
    "query",
    [
        "limit=0", "limit=101", "offset=-1", "action=eaten", "document_id=x",
        "since=yesterday", "since=2026-01-31T12:00:00",
    ],
)
def test_invalid_filters(client, owner, query):
    response = client.get(f"/activity?{query}", headers=owner.headers)
    assert response.status_code == 422


def test_cannot_be_changed(client, owner, document_id):
    [item] = get_activity(client, owner)["items"]
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        for path in ("/activity", f"/documents/{document_id}/activity"):
            assert client.request(method, path, headers=owner.headers).status_code == 405
        path = f"/activity/{item['id']}"
        assert client.request(method, path, headers=owner.headers).status_code == 404


def test_rate_limit(client, people, monkeypatch):
    monkeypatch.setattr(settings, "ACTIVITY_RATE_LIMIT", 1)
    owner, other = people["owner"], people["none"]
    assert client.get("/activity", headers=owner.headers).status_code == 200
    response = client.get("/activity", headers=owner.headers)
    assert response.status_code == 429
    assert int(response.headers["Retry-After"]) > 0
    assert client.get("/activity", headers=other.headers).status_code == 200


# --- In Postgres: the sweeper, and what SQLite does differently ---


class TestWithPostgres:
    pytestmark = pytest.mark.postgres

    @pytest.fixture
    def db_sessionmaker(self, postgres_engine):
        with postgres_engine.begin() as connection:
            connection.execute(text("TRUNCATE users CASCADE"))
        return sessionmaker(bind=postgres_engine)

    @pytest.fixture
    def add_event(self, db_sessionmaker):
        def add(days_ago):
            id = uuid.uuid4()
            with db_sessionmaker.begin() as db:
                db.add(
                    AuditEvent(
                        id=id,
                        created_at=datetime.now(timezone.utc) - timedelta(days=days_ago),
                        owner_id=uuid.uuid4(),
                        document_id=uuid.uuid4(),
                        document_filename="x.txt",
                        action="document.uploaded",
                    )
                )
            return id

        return add

    @pytest.fixture
    def remaining(self, db_sessionmaker, monkeypatch):
        monkeypatch.setattr(sweepers, "SessionLocal", db_sessionmaker)

        def read():
            with db_sessionmaker() as db:
                return set(db.scalars(select(AuditEvent.id)))

        return read

    def test_only_old_events_are_deleted(self, add_event, remaining):
        new = {add_event(0), add_event(364.9)}
        for days in (365.1, 1000):
            add_event(days)

        sweep_audit_events()

        assert remaining() == new

    def test_zero_keeps_them_forever(self, add_event, remaining, monkeypatch):
        monkeypatch.setattr(settings, "AUDIT_RETENTION_DAYS", 0)
        ids = {add_event(0), add_event(10_000)}

        sweep_audit_events()

        assert remaining() == ids

    def test_batches(self, add_event, remaining, monkeypatch):
        monkeypatch.setattr(settings, "SWEEPER_BATCH_SIZE", 2)
        for n in range(5):
            add_event(400 + n)
        with monkeypatch.context() as patch:
            patch.setattr(sweepers, "MAX_AUDIT_BATCHES", 1)
            sweep_audit_events()
        assert len(remaining()) == 3

        sweep_audit_events()

        assert remaining() == set()

    def test_locked_rows_are_skipped(self, add_event, db_sessionmaker):
        add_event(400)
        now = datetime.now(timezone.utc)
        with db_sessionmaker() as first, db_sessionmaker() as second:
            second.execute(text("SET lock_timeout = '2s'"))
            assert delete_audit_events(first, now) == 1
            assert delete_audit_events(second, now) == 0

    def test_whole_life(self, client, people, shared_id, rows):
        owner = people["owner"]
        url = f"/documents/{shared_id}"
        process_document(shared_id)
        client.patch(url, headers=owner.headers, json={"filename": "é.txt"})
        token = client.put(f"{url}/link", headers=owner.headers).json()["token"]
        client.get(f"/public/links/{token}/download")
        client.delete(f"{url}/shares/{people['edit'].id}", headers=owner.headers)
        assert client.delete(url, headers=owner.headers).status_code == 204

        expected = [
            "document.uploaded", "share.added", "share.added", "document.processed",
            "document.renamed", "link.enabled", "link.downloaded", "share.removed",
            "document.deleted",
        ]
        assert get_actions(client, owner, f"{url}/activity") == expected[::-1]
        since = get_activity(client, owner)["items"][0]["created_at"]
        assert get_actions(client, owner, since=since) == ["document.deleted"]

    def test_deleting_the_actor_keeps_the_event(
        self, client, people, shared_id, rows, db_sessionmaker
    ):
        client.get(f"/documents/{shared_id}/download", headers=people["view"].headers)
        with db_sessionmaker.begin() as db:
            db.delete(db.get(User, people["view"].id))

        row = rows()[-1]
        assert row.actor_user_id is None
        assert row.actor_email == "view@example.com"


# --- Notifications ---


@pytest.fixture
def notified(bus):
    """Returns a function that reads new notifications: {user id: (type, data)}."""

    def read():
        events = {user_id: (e["type"], e["data"]) for user_id, e in bus.published}
        assert len(events) == len(bus.published)  # one for each user
        bus.published.clear()
        return events

    return read


@pytest.fixture
def audience(client, people, shared_id, notified, bus):
    """Also give someone access and take it away again. They shouldn't hear anything."""
    share(client, people, shared_id, "none", "view")
    client.delete(
        f"/documents/{shared_id}/shares/{people['none'].id}",
        headers=people["owner"].headers,
    )
    client.put(f"/documents/{shared_id}/link", headers=people["owner"].headers)
    bus.published.clear()
    return {people[name].id for name in ("owner", "edit", "view")}


@pytest.mark.parametrize("status", ["ready", "failed"])
def test_processing_notifies_everyone_with_access(audience, shared_id, notified, status):
    if status == "ready":
        process_document(shared_id)
    else:
        mark_failed(shared_id, "corrupt")

    events = notified()
    assert set(events) == audience
    for type, data in events.values():
        assert type == "document.processed"
        assert data == {
            "document_id": shared_id,
            "filename": "notes.txt",
            "status": status,
            "page_count": 1 if status == "ready" else None,
            "error_message": None if status == "ready" else "corrupt",
        }


def test_renaming_notifies_everyone_with_access(
    client, people, audience, shared_id, notified
):
    def rename(name):
        response = client.patch(
            f"/documents/{shared_id}",
            headers=people[name].headers,
            json={"filename": "new.txt"},
        )
        return response.status_code

    assert rename("edit") == 200
    events = notified()
    assert set(events) == audience
    expected = {
        "document_id": shared_id, "filename": "new.txt", "old_filename": "notes.txt",
    }
    for event in events.values():
        assert event == ("document.renamed", expected)

    assert rename("edit") == 200  # the same name again
    assert rename("view") == 403
    assert notified() == {}


def test_deleting_notifies_everyone_who_had_access(
    client, people, audience, shared_id, notified
):
    url = f"/documents/{shared_id}"
    assert client.delete(url, headers=people["edit"].headers).status_code == 403
    assert notified() == {}

    client.delete(url, headers=people["owner"].headers)

    events = notified()
    assert set(events) == audience
    for event in events.values():
        assert event == (
            "document.deleted", {"document_id": shared_id, "filename": "notes.txt"},
        )


def test_changes_work_when_the_bus_is_down(client, owner, shared_id, bus, monkeypatch):
    def fail(*args):
        raise ConnectionError

    monkeypatch.setattr(bus, "publish", fail)
    url = f"/documents/{shared_id}"
    response = client.patch(url, headers=owner.headers, json={"filename": "new.txt"})
    assert response.json()["filename"] == "new.txt"
    assert client.delete(url, headers=owner.headers).status_code == 204
