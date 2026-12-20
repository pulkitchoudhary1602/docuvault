"""Viewing documents in the browser: GET .../download?inline=true"""

from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import text

from app.main import app
from app.models import AuditEvent
from app.services.storage import (
    INLINE_CONTENT_TYPES,
    InlineNotAllowedError,
    StorageService,
    get_storage,
)

PASSWORD = "correct-password"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
FILES = {
    "pdf": ("report v2.pdf", b"%PDF-1.4 hello", "application/pdf"),
    "txt": ("notes é.txt", b"hello", "text/plain"),
    "docx": ("letter.docx", b"PK\x03\x04hello", DOCX),
}


def auth_headers(client, email):
    client.post("/auth/register", json={"email": email, "password": PASSWORD})
    response = client.post("/auth/login", data={"username": email, "password": PASSWORD})
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


@pytest.fixture
def owner(client):
    return auth_headers(client, "owner@example.com")


@pytest.fixture
def documents(client, owner):
    """The id of a document of each kind"""
    ids = {}
    for kind, file in FILES.items():
        response = client.post("/documents", headers=owner, files={"file": file})
        assert response.status_code == 201
        ids[kind] = response.json()["id"]
    return ids


@pytest.fixture
def real_storage(client):
    """Signs real URLs, which needs no connection. Only after the uploads!"""
    app.dependency_overrides[get_storage] = StorageService


def headers_of(url):
    """The response headers that a signed URL asks storage for"""
    query = parse_qs(urlsplit(url).query)
    return {name: values[0] for name, values in query.items() if name.startswith("response-")}


def audit_actions(db_sessionmaker):
    with db_sessionmaker() as db:
        # In the order they were added (SQLite)
        return [event.action for event in db.query(AuditEvent).order_by(text("rowid"))]


# --- StorageService ---


def test_storage_downloads_by_default():
    url = StorageService().presigned_download_url("key", "a b.pdf")

    assert headers_of(url) == {"response-content-disposition": "attachment; filename*=UTF-8''a%20b.pdf"}


@pytest.mark.parametrize(
    ("content_type", "expected"),
    [
        ("application/pdf", {}),
        ("text/plain", {"response-content-type": "text/plain; charset=utf-8"}),
    ],
)
def test_storage_inline(content_type, expected):
    url = StorageService().presigned_download_url("key", "x", inline_type=content_type)

    assert headers_of(url) == {
        "response-content-disposition": "inline; filename*=UTF-8''x",
        **expected,
    }


@pytest.mark.parametrize("content_type", [DOCX, "text/html", "image/svg+xml", ""])
def test_storage_refuses_other_types_inline(content_type):
    assert content_type not in INLINE_CONTENT_TYPES
    with pytest.raises(InlineNotAllowedError):
        StorageService().presigned_download_url("key", "x", inline_type=content_type)


# --- Through the API ---


@pytest.mark.parametrize("query", ["", "?inline=false", "?inline=0"])
def test_download_is_unchanged(client, owner, documents, real_storage, db_sessionmaker, query):
    response = client.get(f"/documents/{documents['docx']}/download{query}", headers=owner)

    assert response.status_code == 200
    assert response.json()["expires_in"] == 300
    assert headers_of(response.json()["url"]) == {
        "response-content-disposition": "attachment; filename*=UTF-8''letter.docx"
    }
    assert audit_actions(db_sessionmaker)[-1] == "document.downloaded"


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        ("pdf", {"response-content-disposition": "inline; filename*=UTF-8''report%20v2.pdf"}),
        (
            "txt",
            {
                "response-content-disposition": "inline; filename*=UTF-8''notes%20%C3%A9.txt",
                "response-content-type": "text/plain; charset=utf-8",
            },
        ),
    ],
)
def test_view(client, owner, documents, real_storage, db_sessionmaker, kind, expected):
    response = client.get(f"/documents/{documents[kind]}/download?inline=true", headers=owner)

    assert response.status_code == 200
    assert response.json()["expires_in"] == 300
    assert headers_of(response.json()["url"]) == expected
    assert audit_actions(db_sessionmaker)[-1] == "document.viewed"


def test_docx_can_not_be_viewed(client, owner, documents, real_storage, db_sessionmaker):
    before = audit_actions(db_sessionmaker)

    response = client.get(f"/documents/{documents['docx']}/download?inline=true", headers=owner)

    assert response.status_code == 415
    assert response.json() == {"detail": "Only PDF and text files can be viewed in the browser"}
    assert audit_actions(db_sessionmaker) == before


@pytest.mark.parametrize("kind", ["pdf", "docx"])
def test_view_without_access(client, documents, kind):
    stranger = auth_headers(client, "stranger@example.com")

    response = client.get(f"/documents/{documents[kind]}/download?inline=true", headers=stranger)

    assert response.status_code == 404
    assert client.get(f"/documents/{documents[kind]}/download?inline=true").status_code == 401


def test_shared_user_can_view(client, owner, documents, real_storage, db_sessionmaker):
    viewer = auth_headers(client, "viewer@example.com")
    client.post(
        f"/documents/{documents['pdf']}/shares",
        headers=owner,
        json={"email": "viewer@example.com", "permission": "view"},
    )

    response = client.get(f"/documents/{documents['pdf']}/download?inline=true", headers=viewer)

    assert response.status_code == 200
    assert headers_of(response.json()["url"])["response-content-disposition"].startswith("inline;")


# --- Public links ---


def enable_link(client, owner, document_id):
    return client.put(f"/documents/{document_id}/link", headers=owner).json()["token"]


def test_public_view(client, owner, documents, real_storage, db_sessionmaker):
    token = enable_link(client, owner, documents["pdf"])

    response = client.get(f"/public/links/{token}/download?inline=true")

    assert response.status_code == 200
    assert response.json()["expires_in"] == 300
    assert headers_of(response.json()["url"]) == {
        "response-content-disposition": "inline; filename*=UTF-8''report%20v2.pdf"
    }
    assert audit_actions(db_sessionmaker)[-1] == "link.viewed"

    response = client.get(f"/public/links/{token}/download")
    assert headers_of(response.json()["url"])["response-content-disposition"].startswith(
        "attachment;"
    )
    assert audit_actions(db_sessionmaker)[-1] == "link.downloaded"


def test_public_view_of_docx(client, owner, documents, real_storage, db_sessionmaker):
    token = enable_link(client, owner, documents["docx"])
    before = audit_actions(db_sessionmaker)

    response = client.get(f"/public/links/{token}/download?inline=true")

    assert response.status_code == 415
    assert audit_actions(db_sessionmaker) == before
    assert client.get(f"/public/links/{token}/download").status_code == 200


def test_public_view_with_a_wrong_token(client, owner, documents):
    token = enable_link(client, owner, documents["pdf"])

    response = client.get(f"/public/links/{token}x/download?inline=true")

    assert response.status_code == 404
