import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import Document, DocumentPage
from app.services.documents import clean_filename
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
        "status", "error_message", "page_count", "created_at", "updated_at", "access",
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
    assert response.json()["status"] == "failed"
    assert response.json()["error_message"] == "could not queue processing"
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
    response = upload(client, alice, name="REPORT.PDF", content_type="Application/PDF")

    assert response.status_code == 201
    assert response.json()["content_type"] == "application/pdf"


def test_upload_size_limit(client, alice, storage, monkeypatch):
    monkeypatch.setattr(settings, "MAX_UPLOAD_MB", 1)
    limit = 1024 * 1024

    assert upload(client, alice, content=b"x" * (limit + 1)).status_code == 413
    assert storage.files == {}
    assert upload(client, alice, content=b"x" * limit).status_code == 201


def test_upload_empty_file(client, alice, storage):
    assert upload(client, alice, content=b"").status_code == 400
    assert storage.files == {}


def test_upload_removes_file_if_database_insert_fails(
    client, alice, storage, monkeypatch
):
    def failing_commit(self):
        raise RuntimeError("database is down")

    monkeypatch.setattr(Session, "commit", failing_commit)

    with pytest.raises(RuntimeError, match="database is down"):
        upload(client, alice)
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
