import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import func, select

from app.core.config import settings
from app.models import AuditEvent, DocumentShare, User
from app.services.documents import new_display_name

PASSWORD = "correct-password"


@pytest.fixture
def users(client):
    """Login headers for four users, named after their access to `document`."""
    headers = {}
    for name in ("owner", "edit", "view", "none"):
        email = f"{name}@example.com"
        client.post("/auth/register", json={"email": email, "password": PASSWORD})
        response = client.post(
            "/auth/login", data={"username": email, "password": PASSWORD}
        )
        headers[name] = {"Authorization": f"Bearer {response.json()['access_token']}"}
    return headers


@pytest.fixture
def user_ids(client, users):
    return {
        name: client.get("/auth/me", headers=headers).json()["id"]
        for name, headers in users.items()
    }


def upload(client, headers, name="notes.txt"):
    return client.post(
        "/documents", headers=headers, files={"file": (name, b"hello", "text/plain")}
    ).json()


def share(client, headers, document, email, permission="view"):
    return client.post(
        f"/documents/{document['id']}/shares",
        headers=headers,
        json={"email": email, "permission": permission},
    )


@pytest.fixture
def document(client, users):
    """A document owned by "owner" and shared with "edit" and "view"."""
    document = upload(client, users["owner"])
    for name in ("edit", "view"):
        response = share(client, users["owner"], document, f"{name}@example.com", name)
        assert response.status_code == 201
    return document


REQUESTS = {
    "get": ("GET", "", None),
    "download": ("GET", "/download", None),
    "rename": ("PATCH", "", {"filename": "new.txt"}),
    "delete": ("DELETE", "", None),
    "list shares": ("GET", "/shares", None),
    "create share": (
        "POST", "/shares", {"email": "none@example.com", "permission": "view"},
    ),
}


@pytest.mark.parametrize(
    ("action", "owner", "edit", "view", "none"),
    [
        ("get", 200, 200, 200, 404),
        ("download", 200, 200, 200, 404),
        ("rename", 200, 200, 403, 404),
        ("delete", 204, 403, 403, 404),
        ("list shares", 200, 403, 403, 404),
        ("create share", 201, 403, 403, 404),
    ],
)
def test_permission_table(client, users, document, action, owner, edit, view, none):
    method, path, body = REQUESTS[action]
    url = f"/documents/{document['id']}{path}"
    missing_url = f"/documents/{uuid.uuid4()}{path}"

    def send(user, url=url):
        return client.request(method, url, headers=users[user], json=body)

    assert client.request(method, url, json=body).status_code == 401
    # Without access, the response is the same as for a missing document.
    assert send("none").status_code == none
    assert send("none").json() == send("none", missing_url).json()
    assert send("view").status_code == view
    assert send("edit").status_code == edit
    assert send("owner").status_code == owner  # last, because it may delete it


@pytest.mark.parametrize("name", ["owner", "edit", "view"])
def test_access_field(client, users, document, name):
    response = client.get(f"/documents/{document['id']}", headers=users[name])

    assert response.json()["access"] == name


def test_own_list_has_only_owned_documents(client, users, document):
    owned = client.get("/documents", headers=users["owner"]).json()

    assert [item["access"] for item in owned["items"]] == ["owner"]
    assert client.get("/documents", headers=users["edit"]).json()["total"] == 0


# --- Managing shares ---


def test_create_share(client, users, user_ids):
    document = upload(client, users["owner"])

    response = share(client, users["owner"], document, "  VIEW@Example.com ")

    assert response.status_code == 201
    body = response.json()
    assert set(body) == {"user_id", "email", "permission", "created_at"}
    assert body["user_id"] == user_ids["view"]
    assert body["email"] == "view@example.com"
    assert body["permission"] == "view"


def test_update_share(client, users, document):
    response = share(client, users["owner"], document, "view@example.com", "edit")

    assert response.status_code == 200
    assert response.json()["permission"] == "edit"
    shares = client.get(
        f"/documents/{document['id']}/shares", headers=users["owner"]
    ).json()
    assert {s["email"]: s["permission"] for s in shares} == {
        "edit@example.com": "edit",
        "view@example.com": "edit",
    }


@pytest.mark.parametrize(
    ("email", "permission", "code"),
    [
        ("nobody@example.com", "view", 404),
        ("owner@example.com", "view", 400),
        ("OWNER@example.com", "view", 400),
        ("none@example.com", "owner", 422),
        ("not an email", "view", 422),
    ],
)
def test_invalid_share(client, users, document, email, permission, code):
    response = share(client, users["owner"], document, email, permission)

    assert response.status_code == code


@pytest.mark.parametrize(
    ("remover", "grantee", "code"),
    [
        ("owner", "view", 204),
        ("view", "view", 204),
        ("edit", "edit", 204),
        ("edit", "view", 403),
        ("view", "edit", 403),
        ("none", "view", 404),
        ("none", "none", 404),
        ("owner", "none", 404),
        ("owner", "owner", 404),
    ],
)
def test_remove_share(client, users, user_ids, document, remover, grantee, code):
    url = f"/documents/{document['id']}"

    response = client.delete(
        f"{url}/shares/{user_ids[grantee]}", headers=users[remover]
    )

    assert response.status_code == code
    if code == 204:
        assert client.get(url, headers=users[grantee]).status_code == 404
    else:
        assert client.get(url, headers=users["view"]).status_code == 200


def test_deleting_a_document_deletes_its_shares(
    client, users, document, db_sessionmaker
):
    client.delete(f"/documents/{document['id']}", headers=users["owner"])

    with db_sessionmaker() as db:
        assert db.scalar(select(func.count()).select_from(DocumentShare)) == 0
    body = client.get("/documents/shared-with-me", headers=users["view"]).json()
    assert body["total"] == 0


def test_deleting_a_user_deletes_their_shares(
    client, users, user_ids, document, db_sessionmaker
):
    with db_sessionmaker.begin() as db:
        db.delete(db.get(User, uuid.UUID(user_ids["view"])))

    shares = client.get(
        f"/documents/{document['id']}/shares", headers=users["owner"]
    ).json()
    assert [s["email"] for s in shares] == ["edit@example.com"]


# --- Shared with me ---


def test_shared_with_me(client, users, document):
    response = client.get("/documents/shared-with-me", headers=users["edit"])

    assert response.status_code == 200
    expected = {**document, "access": "edit", "owner_email": "owner@example.com"}
    assert response.json() == {
        "items": [expected], "total": 1, "limit": 20, "offset": 0,
    }


@pytest.mark.parametrize("name", ["owner", "none"])
def test_nothing_shared_with_me(client, users, document, name):
    body = client.get("/documents/shared-with-me", headers=users[name]).json()

    assert (body["items"], body["total"]) == ([], 0)


def test_shared_with_me_is_newest_share_first_and_paginated(
    client, users, db_sessionmaker
):
    names = ["1.txt", "2.txt", "3.txt"]
    # Share in the opposite order of uploading.
    documents = [upload(client, users["owner"], name) for name in reversed(names)]
    for doc in documents:
        share(client, users["owner"], doc, "view@example.com")
    with db_sessionmaker.begin() as db:
        # SQLite timestamps only have whole seconds, so set distinct ones.
        for row in db.scalars(select(DocumentShare)):
            day = int(row.document.filename[0])
            row.created_at = datetime(2026, 1, day, tzinfo=timezone.utc)

    def get(**params):
        body = client.get(
            "/documents/shared-with-me", headers=users["view"], params=params
        ).json()
        return [item["filename"] for item in body["items"]], body["total"]

    assert get() == (["3.txt", "2.txt", "1.txt"], 3)
    assert get(limit=2) == (["3.txt", "2.txt"], 3)
    assert get(limit=2, offset=2) == (["1.txt"], 3)


# --- Renaming ---


def test_rename_keeps_the_stored_file(client, users, document, storage):
    keys = list(storage.files)

    response = client.patch(
        f"/documents/{document['id']}",
        headers=users["edit"],
        json={"filename": "../Final report.pdf"},
    )

    assert response.status_code == 200
    assert response.json()["filename"] == "Final report.txt"
    assert response.json()["access"] == "edit"
    assert list(storage.files) == keys
    download = client.get(
        f"/documents/{document['id']}/download", headers=users["view"]
    )
    assert download.json()["url"].endswith(keys[0])


@pytest.mark.parametrize(
    ("new", "expected"),
    [
        ("report", "report.PDF"),
        ("report.pdf", "report.PDF"),
        ("report.txt", "report.PDF"),
        ("report.v2", "report.v2.PDF"),
        ("a/b\\c?.pdf", "c_.PDF"),
        ("x" * 255, "x" * 150 + ".PDF"),
        ("a." + "x" * 253, "a." + "x" * 148 + ".PDF"),
    ],
)
def test_new_display_name(new, expected):
    assert new_display_name(new, "old.PDF") == expected


@pytest.mark.parametrize(("filename", "code"), [("", 422), ("...", 400), ("a/", 400)])
def test_rename_to_invalid_name(client, users, document, filename, code):
    response = client.patch(
        f"/documents/{document['id']}",
        headers=users["owner"],
        json={"filename": filename},
    )

    assert response.status_code == code


def test_sharing_again_with_the_same_permission_does_nothing(
    client, users, document, bus, redis_client, db_sessionmaker
):
    def count_events():
        with db_sessionmaker() as db:
            return db.scalar(select(func.count()).select_from(AuditEvent))

    bus.published.clear()
    before = count_events()
    versions = {key: redis_client.get(key) for key in redis_client.keys("search_version:*")}

    response = share(client, users["owner"], document, "view@example.com", "view")

    assert response.status_code == 200
    assert response.json()["permission"] == "view"
    assert bus.published == []
    assert count_events() == before
    assert versions == {k: redis_client.get(k) for k in redis_client.keys("search_version:*")}

    share(client, users["owner"], document, "view@example.com", "edit")
    assert len(bus.published) == 1
    assert count_events() == before + 1


def test_share_rate_limit(client, users, document, monkeypatch, redis_client):
    redis_client.flushall()
    monkeypatch.setattr(settings, "SHARE_RATE_LIMIT", 2)

    codes = [
        share(client, users["owner"], document, "nobody@example.com").status_code
        for _ in range(3)
    ]

    assert codes == [404, 404, 429]
    # Others have their own limit.
    assert share(client, users["edit"], document, "nobody@example.com").status_code == 403
