import uuid
from datetime import datetime, timezone

import pytest
from boto3.exceptions import S3UploadFailedError
from botocore.exceptions import ClientError, ConnectTimeoutError, ReadTimeoutError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings, settings
from app.db.session import get_db
from app.main import app
from app.models import AuditEvent, Document, DocumentPage
from app.services.documents import clean_filename
from app.services.storage import StorageService
from app.tasks.documents import process_document

PASSWORD = "correct-password"


def auth_headers(client, email):
    client.post("/auth/register", json={"email": email, "password": PASSWORD})
    response = client.post("/auth/login", data={"username": email, "password": PASSWORD})
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


@pytest.fixture
def alice(client):
    return auth_headers(client, "alice@example.com")


@pytest.fixture
def bob(client):
    return auth_headers(client, "bob@example.com")


def upload(client, headers, name="notes.txt", content=b"hello", content_type="text/plain"):
    return client.post(
        "/documents", headers=headers, files={"file": (name, content, content_type)}
    )


def test_upload_success(client, alice, storage, queued):
    response = upload(client, alice)

    assert response.status_code == 201
    body = response.json()
    assert set(body) == {
        "id", "filename", "content_type", "size_bytes",
        "status", "error_message", "page_count", "ocr_used", "ocr_truncated",
        "created_at", "updated_at", "access",
    }
    assert body["filename"] == "notes.txt"
    assert body["size_bytes"] == 5
    assert body["status"] == "processing"
    assert queued == [body["id"]]

    user_id = client.get("/auth/me", headers=alice).json()["id"]
    assert storage.files == {f"{user_id}/{body['id']}/notes.txt": b"hello"}


def test_upload_when_queue_is_down(client, alice, storage, monkeypatch):
    def failing_delay(document_id):
        raise ConnectionError("Redis is down")

    monkeypatch.setattr(process_document, "delay", failing_delay)

    response = upload(client, alice)

    assert response.status_code == 201
    assert response.json()["status"] == "processing"  # the sweeper will queue it
    assert response.json()["error_message"] is None
    assert len(storage.files) == 1


def test_upload_without_token(client, storage):
    assert upload(client, headers={}).status_code == 401
    assert storage.files == {}


@pytest.mark.parametrize(
    ("name", "content_type"),
    [
        ("virus.exe", "application/octet-stream"),
        ("virus.exe", "text/plain"),
        ("notes.txt", "application/pdf"),
        ("noextension", "text/plain"),
    ],
)
def test_upload_bad_type(client, alice, storage, name, content_type):
    assert upload(client, alice, name=name, content_type=content_type).status_code == 415
    assert storage.files == {}


def test_upload_type_check_ignores_case(client, alice):
    response = upload(client, alice, "REPORT.PDF", b"%PDF-1.4", "Application/PDF")

    assert response.status_code == 201
    assert response.json()["content_type"] == "application/pdf"


def test_upload_size_limit(client, alice, storage, monkeypatch):
    monkeypatch.setattr(settings, "MAX_UPLOAD_MB", 1)
    limit = 1024 * 1024

    assert upload(client, alice, content=b"x" * (limit + 1)).status_code == 413
    assert storage.files == {}
    assert upload(client, alice, content=b"x" * limit).status_code == 201


MB = 1024 * 1024


def test_storage_quota(client, alice, bob, storage, monkeypatch):
    monkeypatch.setattr(settings, "USER_STORAGE_QUOTA_MB", 2)
    first = upload(client, alice, content=b"x" * MB).json()
    assert upload(client, alice, content=b"x" * MB).status_code == 201

    response = upload(client, alice, content=b"x")

    assert response.status_code == 413
    assert response.json()["detail"].startswith("Your documents can have 2 MB in total")
    assert storage.upload_count == 2
    assert upload(client, bob).status_code == 201

    client.delete(f"/documents/{first['id']}", headers=alice)
    assert upload(client, alice, content=b"x" * MB).status_code == 201


def test_storage_quota_with_uploads_at_the_same_time(client, alice, storage, monkeypatch):
    monkeypatch.setattr(settings, "USER_STORAGE_QUOTA_MB", 1)
    real_upload = storage.upload

    def upload_during_another(*args):
        monkeypatch.setattr(storage, "upload", real_upload)
        assert upload(client, alice, content=b"x" * MB).status_code == 201
        real_upload(*args)

    monkeypatch.setattr(storage, "upload", upload_during_another)

    assert upload(client, alice, content=b"x" * MB).status_code == 413
    assert len(storage.files) == 1
    assert client.get("/documents", headers=alice).json()["total"] == 1


def test_upload_empty_file(client, alice, storage):
    assert upload(client, alice, content=b"").status_code == 400
    assert storage.files == {}


def test_upload_removes_file_if_database_insert_fails(
    client, alice, storage, monkeypatch
):
    def failing_commit(self):
        raise RuntimeError("database is down")

    monkeypatch.setattr(Session, "commit", failing_commit)

    assert upload(client, alice).status_code == 500
    assert storage.upload_count == 1
    assert storage.files == {}


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        ("report.pdf", "report.pdf"),
        ("../../etc/notes.txt", "notes.txt"),
        ("C:\\Users\\me\\notes.txt", "notes.txt"),
        ('a<b>:"c".txt', "a_b___c_.txt"),
        ("résumé (1).pdf", "résumé (1).pdf"),
        ("x" * 500 + ".pdf", "x" * 150 + ".pdf"),
    ],
)
def test_clean_filename(raw, clean):
    assert clean_filename(raw) == clean


def test_list_returns_only_my_documents(client, alice, bob):
    mine = upload(client, alice).json()
    upload(client, bob)

    body = client.get("/documents", headers=alice).json()

    assert body == {"items": [mine], "total": 1, "limit": 20, "offset": 0}


def test_list_is_newest_first_and_paginated(client, alice, db_sessionmaker):
    ids = [upload(client, alice).json()["id"] for _ in range(3)]
    with db_sessionmaker() as db:
        # SQLite timestamps only have whole seconds, so set distinct ones.
        for day, document_id in enumerate(ids, start=1):
            document = db.get(Document, uuid.UUID(document_id))
            document.created_at = datetime(2026, 1, day, tzinfo=timezone.utc)
        db.commit()

    body = client.get("/documents?limit=2&offset=1", headers=alice).json()

    assert [item["id"] for item in body["items"]] == [ids[1], ids[0]]
    assert body["total"] == 3
    assert client.get("/documents?limit=101", headers=alice).status_code == 422


def test_get_document(client, alice):
    document = upload(client, alice).json()

    response = client.get(f"/documents/{document['id']}", headers=alice)

    assert response.status_code == 200
    assert response.json() == document


def test_get_unknown_document(client, alice):
    assert client.get(f"/documents/{uuid.uuid4()}", headers=alice).status_code == 404


def test_other_users_document_is_not_found(client, alice, bob, storage):
    url = f"/documents/{upload(client, alice).json()['id']}"

    assert client.get(url, headers=bob).status_code == 404
    assert client.get(f"{url}/download", headers=bob).status_code == 404
    assert client.delete(url, headers=bob).status_code == 404

    assert client.get(url, headers=alice).status_code == 200
    assert len(storage.files) == 1


def test_download_returns_url(client, alice, storage):
    document = upload(client, alice).json()

    response = client.get(f"/documents/{document['id']}/download", headers=alice)

    assert response.status_code == 200
    key = next(iter(storage.files))
    assert response.json() == {"url": f"http://storage.test/{key}", "expires_in": 300}


def test_delete_removes_pages(client, alice, db_sessionmaker):
    document_id = upload(client, alice).json()["id"]
    with db_sessionmaker.begin() as db:
        db.add(
            DocumentPage(
                document_id=uuid.UUID(document_id), page_number=1, content="hello"
            )
        )

    assert client.delete(f"/documents/{document_id}", headers=alice).status_code == 204

    with db_sessionmaker() as db:
        assert db.query(DocumentPage).count() == 0


def test_delete_removes_row_and_file(client, alice, storage):
    url = f"/documents/{upload(client, alice).json()['id']}"
    assert len(storage.files) == 1

    assert client.delete(url, headers=alice).status_code == 204

    assert storage.files == {}
    assert client.get(url, headers=alice).status_code == 404
    assert client.get("/documents", headers=alice).json()["total"] == 0


# --- File signatures ---

DOCX_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


@pytest.mark.parametrize(
    ("name", "content_type", "content", "code"),
    [
        ("a.pdf", "application/pdf", b"%PDF-1.7 ...", 201),
        ("a.pdf", "application/pdf", b"hello", 415),
        ("a.pdf", "application/pdf", b"%PD", 415),
        ("a.pdf", "application/pdf", b"PK\x03\x04", 415),
        ("a.docx", DOCX_TYPE, b"PK\x03\x04...", 201),
        ("a.docx", DOCX_TYPE, b"%PDF-1.7", 415),
        ("a.txt", "text/plain", b"%PDF-1.7", 201),
    ],
)
def test_signature(client, alice, storage, name, content_type, content, code):
    response = upload(client, alice, name, content, content_type)

    assert response.status_code == code
    if code == 201:
        assert list(storage.files.values()) == [content]  # all of it
    else:
        assert response.json() == {"detail": "The file's content doesn't match its type"}
        assert storage.files == {}


# --- Storage problems ---

STORAGE_ERRORS = [
    ConnectTimeoutError(endpoint_url="http://storage-host"),
    ReadTimeoutError(endpoint_url="http://storage-host"),
    ClientError({"Error": {"Code": "AccessDenied"}}, "PutObject"),
    S3UploadFailedError("storage-host"),
]


@pytest.mark.parametrize("error", STORAGE_ERRORS, ids=lambda e: type(e).__name__)
def test_upload_when_storage_is_down(client, alice, storage, monkeypatch, error):
    def fail(*args):
        raise error

    monkeypatch.setattr(storage, "upload", fail)

    response = upload(client, alice)

    assert response.status_code == 503
    assert response.json() == {"detail": "File storage is unavailable, try again later"}
    assert response.headers["X-Request-ID"]
    assert client.get("/documents", headers=alice).json()["total"] == 0


def test_delete_when_storage_is_down(client, alice, storage, monkeypatch, caplog):
    def fail(key):
        raise STORAGE_ERRORS[0]

    url = f"/documents/{upload(client, alice).json()['id']}"
    monkeypatch.setattr(storage, "delete", fail)

    assert client.delete(url, headers=alice).status_code == 204
    assert client.get(url, headers=alice).status_code == 404
    assert "could not delete the file" in caplog.text


def test_failed_cleanup_does_not_hide_the_error(
    client, alice, storage, monkeypatch, caplog
):
    def failing_commit(self):
        raise RuntimeError("database is down")

    def fail(key):
        raise STORAGE_ERRORS[0]

    monkeypatch.setattr(Session, "commit", failing_commit)
    monkeypatch.setattr(storage, "delete", fail)

    assert upload(client, alice).status_code == 500  # not 503
    assert "database is down" in caplog.text


def test_no_transaction_during_storage_calls(
    client, alice, storage, monkeypatch, db_sessionmaker
):
    sessions, in_transaction = [], []

    def tracked_db():
        with db_sessionmaker() as db:
            sessions.append(db)
            yield db

    def track(name):
        original = getattr(storage, name)

        def call(*args):
            in_transaction.append((name, sessions[-1].in_transaction()))
            return original(*args)

        monkeypatch.setattr(storage, name, call)

    monkeypatch.setitem(app.dependency_overrides, get_db, tracked_db)
    track("upload")
    track("delete")

    document_id = upload(client, alice).json()["id"]
    assert client.delete(f"/documents/{document_id}", headers=alice).status_code == 204

    assert in_transaction == [("upload", False), ("delete", False)]


def test_storage_client_settings():
    config = StorageService().client.meta.config

    assert (config.connect_timeout, config.read_timeout) == (3, 10)
    assert config.retries["total_max_attempts"] == 2


# --- Processing again ---


@pytest.fixture
def failed_id(client, alice, db_sessionmaker, queued):
    document_id = upload(client, alice).json()["id"]
    with db_sessionmaker.begin() as db:
        document = db.get(Document, uuid.UUID(document_id))
        document.status = "failed"
        document.error_message = "oops"
        document.started_at = datetime.now(timezone.utc)
        document.requeue_count = 3
    queued.clear()
    return document_id


def reprocess(client, headers, document_id):
    return client.post(f"/documents/{document_id}/reprocess", headers=headers)


def test_reprocess(
    client, alice, bob, failed_id, queued, bus, redis_client, db_sessionmaker
):
    share = {"email": "bob@example.com", "permission": "edit"}
    client.post(f"/documents/{failed_id}/shares", headers=alice, json=share)
    bus.published.clear()
    bob_id = client.get("/auth/me", headers=bob).json()["id"]
    version = int(redis_client.get(f"search_version:{bob_id}"))

    response = reprocess(client, alice, failed_id)

    assert response.status_code == 202
    body = response.json()
    assert (body["status"], body["error_message"]) == ("processing", None)
    assert queued == [failed_id]
    assert int(redis_client.get(f"search_version:{bob_id}")) == version + 1
    assert [(e["type"], e["data"]["status"]) for _, e in bus.published] == [
        ("document.processed", "processing")
    ] * 2
    with db_sessionmaker() as db:
        document = db.get(Document, uuid.UUID(failed_id))
        assert (document.started_at, document.requeue_count) == (None, 0)
        actions = db.scalars(select(AuditEvent.action)).all()
        assert actions.count("document.reprocess_requested") == 1

    assert reprocess(client, alice, failed_id).status_code == 409
    assert queued == [failed_id]


@pytest.mark.parametrize("status", ["processing", "ready"])
def test_reprocess_needs_a_failed_document(
    client, alice, failed_id, queued, db_sessionmaker, status
):
    with db_sessionmaker.begin() as db:
        db.get(Document, uuid.UUID(failed_id)).status = status

    assert reprocess(client, alice, failed_id).status_code == 409
    assert queued == []


def test_only_the_owner_may_reprocess(client, alice, bob, failed_id, queued):
    assert reprocess(client, bob, failed_id).status_code == 404
    share = {"email": "bob@example.com", "permission": "edit"}
    client.post(f"/documents/{failed_id}/shares", headers=alice, json=share)
    assert reprocess(client, bob, failed_id).status_code == 403
    assert reprocess(client, {}, failed_id).status_code == 401
    assert queued == []


def test_reprocess_rate_limit(client, alice, failed_id, monkeypatch):
    monkeypatch.setattr(settings, "REPROCESS_RATE_LIMIT", 2)

    codes = [reprocess(client, alice, failed_id).status_code for _ in range(3)]

    assert codes == [202, 409, 429]


def test_reprocess_when_queue_is_down(client, alice, failed_id, monkeypatch):
    monkeypatch.setattr(process_document, "delay", lambda id: 1 / 0)

    response = reprocess(client, alice, failed_id)

    assert (response.status_code, response.json()["status"]) == (202, "processing")


# --- The public address of storage ---


@pytest.mark.parametrize(
    ("public", "expected"),
    [
        (None, "http://storage:9000/"),
        ("https://files.example.com", "https://files.example.com/"),
        ("http://127.0.0.1:9020", "http://127.0.0.1:9020/"),
    ],
)
def test_download_urls_use_the_public_address(monkeypatch, public, expected):
    monkeypatch.setattr(settings, "S3_ENDPOINT_URL", "http://storage:9000")
    monkeypatch.setattr(settings, "S3_PUBLIC_ENDPOINT_URL", public)
    storage = StorageService()

    url = storage.presigned_download_url("some-key", "report.pdf")

    assert url.startswith(f"{expected}{settings.S3_BUCKET}/some-key?")
    assert "X-Amz-SignedHeaders=host&" in url
    # Everything else stays inside.
    assert storage.client.meta.endpoint_url == "http://storage:9000"
    with pytest.raises(Exception):
        storage.ping()
    assert storage._ping_client.meta.endpoint_url == "http://storage:9000"


def test_signature_depends_on_the_public_host(monkeypatch):
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    monkeypatch.setattr("botocore.auth.get_current_datetime", lambda *a, **k: now)
    signatures = set()
    for host in ("a.example.com", "b.example.com"):
        monkeypatch.setattr(settings, "S3_PUBLIC_ENDPOINT_URL", f"https://{host}")
        url = StorageService().presigned_download_url("some-key", "report.pdf")
        signatures.add(url.partition("X-Amz-Signature=")[2].partition("&")[0])

    assert len(signatures) == 2


@pytest.mark.parametrize(("value", "expected"), [("", None), ("http://x", "http://x")])
def test_public_address_may_be_empty(monkeypatch, value, expected):
    monkeypatch.setenv("S3_PUBLIC_ENDPOINT_URL", value)

    assert Settings(_env_file=None).S3_PUBLIC_ENDPOINT_URL == expected
