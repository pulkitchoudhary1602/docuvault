import json
import logging
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.orm import sessionmaker

from app.api import links as links_api
from app.core import rate_limit
from app.core.config import settings
from app.core.logging import AppHandler, configure_logging
from app.main import app
from app.models import Document, DocumentLink
from app.services import links as link_service

PASSWORD = "correct-password"


def auth_headers(client, name):
    email = f"{name}@example.com"
    client.post("/auth/register", json={"email": email, "password": PASSWORD})
    response = client.post("/auth/login", data={"username": email, "password": PASSWORD})
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


@pytest.fixture
def users(client):
    return {name: auth_headers(client, name) for name in ("owner", "edit", "view", "none")}


@pytest.fixture
def owner(users):
    return users["owner"]


@pytest.fixture
def document(client, users):
    """A document owned by "owner" and shared with "edit" and "view"."""
    document = client.post(
        "/documents",
        headers=users["owner"],
        files={"file": ("notes.txt", b"hello", "text/plain")},
    ).json()
    for name in ("edit", "view"):
        client.post(
            f"/documents/{document['id']}/shares",
            headers=users["owner"],
            json={"email": f"{name}@example.com", "permission": name},
        )
    return document


@pytest.fixture
def url(document):
    return f"/documents/{document['id']}/link"


@pytest.fixture
def token(client, owner, url):
    return client.put(url, headers=owner).json()["token"]


@pytest.fixture
def clock(monkeypatch):
    time = {"now": 6010.0}  # ten seconds into a window
    monkeypatch.setattr(rate_limit, "current_time", lambda: time["now"])
    return time


def get_public(client, token, path=""):
    return client.get(f"/public/links/{token}{path}")


def count_links(db_sessionmaker):
    with db_sessionmaker() as db:
        return db.scalar(select(func.count()).select_from(DocumentLink))


# --- For the owner ---


def test_disabled_at_first(client, owner, url):
    response = client.get(url, headers=owner)

    assert response.status_code == 200
    assert response.json() == {"enabled": False, "token": None}


def test_enable(client, owner, url, db_sessionmaker):
    response = client.put(url, headers=owner)

    assert response.status_code == 200
    token = response.json()["token"]
    assert response.json() == {"enabled": True, "token": token}
    assert link_service.TOKEN.fullmatch(token)
    for _ in range(2):
        assert client.get(url, headers=owner).json() == response.json()
        assert client.put(url, headers=owner).json() == response.json()
    assert count_links(db_sessionmaker) == 1
    with db_sessionmaker() as db:
        assert db.scalar(select(DocumentLink.link_id)) == token.split(".")[0]


def test_enable_at_the_same_time(client, owner, url, token, monkeypatch):
    real, calls = link_service.get_token, []

    def miss_the_first_time(*args):
        calls.append(args)
        return None if len(calls) == 1 else real(*args)

    monkeypatch.setattr(link_service, "get_token", miss_the_first_time)

    assert client.put(url, headers=owner).json()["token"] == token


def test_regenerate(client, owner, url, token):
    response = client.post(f"{url}/regenerate", headers=owner)

    assert response.status_code == 200
    new = response.json()["token"]
    assert response.json() == {"enabled": True, "token": new}
    assert new.split(".")[0] != token.split(".")[0]
    assert get_public(client, token).status_code == 404
    assert get_public(client, new).status_code == 200
    assert client.get(url, headers=owner).json()["token"] == new


def test_regenerate_does_not_enable(client, owner, url):
    assert client.post(f"{url}/regenerate", headers=owner).status_code == 409
    assert client.get(url, headers=owner).json()["enabled"] is False


def test_disable(client, owner, url, token):
    for _ in range(2):
        assert client.delete(url, headers=owner).status_code == 204

    assert get_public(client, token).status_code == 404
    assert get_public(client, token, "/download").status_code == 404
    assert client.get(url, headers=owner).json() == {"enabled": False, "token": None}
    assert client.put(url, headers=owner).json()["token"] != token
    assert get_public(client, token).status_code == 404


@pytest.mark.parametrize(
    ("method", "path"),
    [("GET", ""), ("PUT", ""), ("POST", "/regenerate"), ("DELETE", "")],
)
def test_only_for_the_owner(client, users, url, token, method, path):
    for name, code in {"edit": 403, "view": 403, "none": 404}.items():
        response = client.request(method, url + path, headers=users[name])
        assert response.status_code == code
        assert token not in response.text
    assert client.request(method, url + path).status_code == 401
    missing = f"/documents/{uuid.uuid4()}/link{path}"
    assert client.request(method, missing, headers=users["owner"]).status_code == 404

    assert client.get(url, headers=users["owner"]).json()["token"] == token


# --- For everyone ---


def test_public_metadata(client, document, token):
    response = get_public(client, token)

    assert response.status_code == 200
    assert response.json() == {
        key: document[key]
        for key in ("filename", "content_type", "size_bytes", "created_at")
    }


@pytest.mark.parametrize("status", ["processing", "ready", "failed"])
def test_public_download(client, owner, document, token, status, db_sessionmaker):
    with db_sessionmaker() as db:
        db.get(Document, uuid.UUID(document["id"])).status = status
        db.commit()

    response = get_public(client, token, "/download")

    assert response.status_code == 200
    assert response.json()["url"].startswith("http://storage.test/")
    private = client.get(f"/documents/{document['id']}/download", headers=owner)
    assert response.json() == private.json()


def with_last_changed(token):
    return token[:-1] + ("A" if token[-1] != "A" else "B")


def make_invalid_tokens(token):
    link_id, signature = token.split(".")
    unknown = "A" * 22
    return [
        with_last_changed(token),
        f"{link_id}.{'A' * 43}",
        f"{with_last_changed(link_id)}.{signature}",
        f"{unknown}.{link_service.sign(unknown)}",  # valid, but there's no such link
        f"-.{link_service.sign('-')}",
        link_id,
        f"{link_id}.",
        f".{signature}",
        f"{token}=",
        f"{token}.x",
        f"{token}%0A",
        "x",
        ".",
        "%00",
        f"{'%C3%A9' * 22}.{'%C3%A9' * 43}",
        "a%2Fb",
        "x" * 5000,
    ]


@pytest.mark.parametrize("path", ["", "/download"])
def test_invalid_tokens_look_the_same(client, users, url, token, path, monkeypatch):
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", False)
    owner = users["owner"]
    responses = [get_public(client, bad, path) for bad in make_invalid_tokens(token)]
    assert get_public(client, token, path).status_code == 200  # they were invalid

    new = client.post(f"{url}/regenerate", headers=owner).json()["token"]
    responses.append(get_public(client, token, path))  # replaced
    client.delete(url, headers=owner)
    responses.append(get_public(client, new, path))  # disabled
    last = client.put(url, headers=owner).json()["token"]
    client.delete(url.removesuffix("/link"), headers=owner)
    responses.append(get_public(client, last, path))  # its document was deleted

    assert {response.status_code for response in responses} == {404}
    assert len({response.content for response in responses}) == 1


@pytest.mark.postgres
def test_invalid_tokens_in_postgres(postgres_engine):
    with postgres_engine.begin() as connection:
        connection.execute(text("TRUNCATE users CASCADE"))
    with sessionmaker(bind=postgres_engine)() as db:
        for token in ["\x00", f"{'A' * 21}\x00.{'A' * 43}", link_service.make_token("A" * 22)]:
            assert link_service.get_document_by_token(db, token) is None


def test_all_tokens_take_the_same_steps(db_sessionmaker, token, monkeypatch):
    calls = []
    real = link_service.hmac.compare_digest
    monkeypatch.setattr(
        link_service.hmac, "compare_digest", lambda *args: calls.append(args) or real(*args)
    )
    with db_sessionmaker() as db:
        for bad in make_invalid_tokens(token):
            before = len(calls)
            assert link_service.get_document_by_token(db, bad) is None
            assert len(calls) == before + 1


def test_new_secret_key_invalidates_links(client, owner, token, db_sessionmaker, monkeypatch):
    monkeypatch.setattr(settings, "SECRET_KEY", "another-key-that-is-at-least-32-bytes")
    assert get_public(client, token).status_code == 404


def test_deleting_the_document_removes_the_link(
    client, owner, url, token, db_sessionmaker
):
    assert count_links(db_sessionmaker) == 1

    assert client.delete(url.removesuffix("/link"), headers=owner).status_code == 204

    assert count_links(db_sessionmaker) == 0


def test_response_headers(client, token, clock, monkeypatch):
    responses = [get_public(client, token), get_public(client, token, "/download")]
    responses += [get_public(client, "wrong"), get_public(client, "a/b/c")]
    monkeypatch.setattr(settings, "PUBLIC_LINK_RATE_LIMIT", 1)
    responses.append(get_public(client, token))

    assert [r.status_code for r in responses] == [200, 200, 404, 404, 429]
    for response in responses:
        assert response.headers["Cache-Control"] == "no-store"
        assert response.headers["Referrer-Policy"] == "no-referrer"


# --- What a link doesn't do ---


def test_token_is_useless_elsewhere(client, users, document, token):
    bearer = {"Authorization": f"Bearer {token}"}
    path = f"/documents/{document['id']}"
    for headers in (bearer, {}):
        for url in (
            path, f"{path}/download", f"{path}/shares", f"{path}/link",
            "/documents", "/documents/shared-with-me", "/search?q=notes", "/auth/me",
        ):
            assert client.get(url, headers=headers).status_code == 401
            separator = "&" if "?" in url else "?"
            response = client.get(f"{url}{separator}token={token}", headers=headers)
            assert response.status_code == 401
    for url in (path, f"{path}/download"):
        assert client.get(url, headers=users["none"]).status_code == 404
    assert client.get(f"/documents/{token}", headers=users["none"]).status_code == 422
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        response = client.request(method, f"/public/links/{token}", headers=bearer)
        assert response.status_code == 405


def test_not_in_lists(client, users, token):
    assert get_public(client, token).status_code == 200
    client.get(f"/public/links/{token}", headers=users["none"])  # used while logged in

    for url in ("/documents", "/documents/shared-with-me"):
        assert client.get(url, headers=users["none"]).json()["total"] == 0


class TestWithPostgres:
    pytestmark = pytest.mark.postgres

    @pytest.fixture
    def db_sessionmaker(self, postgres_engine):
        with postgres_engine.begin() as connection:
            connection.execute(text("TRUNCATE users CASCADE"))
        return sessionmaker(bind=postgres_engine)

    def test_not_in_search(self, client, users, token):
        client.get(f"/public/links/{token}/download", headers=users["none"])

        def count(name):
            response = client.get("/search?q=notes", headers=users[name])
            assert response.status_code == 200
            return response.json()["total"]

        assert count("owner") == 1
        assert count("none") == 0

    def test_whole_life(self, client, owner, url, token, db_sessionmaker):
        assert client.put(url, headers=owner).json()["token"] == token
        new = client.post(f"{url}/regenerate", headers=owner).json()["token"]
        assert get_public(client, token).status_code == 404
        assert get_public(client, new).status_code == 200
        client.delete(url.removesuffix("/link"), headers=owner)
        assert count_links(db_sessionmaker) == 0


# --- Rate limits ---


@pytest.fixture(params=["redis", "no redis"])
def with_or_without_redis(request, redis_server, token):
    redis_server.connected = request.param == "redis"


def test_overall_limit(client, token, clock, with_or_without_redis):
    codes = [get_public(client, token).status_code for _ in range(30)]
    codes += [get_public(client, token, "/download").status_code for _ in range(30)]
    assert set(codes) == {200}

    blocked = get_public(client, token)
    assert blocked.status_code == 429
    assert blocked.headers["Retry-After"] == "50"
    assert TestClient(app, client=("10.0.0.9", 1)).get(
        f"/public/links/{token}"
    ).status_code == 200

    clock["now"] = 6060.0
    assert get_public(client, token).status_code == 200


def test_failure_limit(client, token, clock, with_or_without_redis):
    codes = [get_public(client, "wrong").status_code for _ in range(10)]
    assert codes == [404] * 10

    # Also for the right token, or it could still be found by guessing.
    for blocked in (get_public(client, "wrong"), get_public(client, token, "/download")):
        assert blocked.status_code == 429
        assert blocked.headers["Retry-After"] == "50"
    other_ip = TestClient(app, client=("10.0.0.9", 1))
    assert get_public(other_ip, token).status_code == 200

    clock["now"] = 6060.0
    assert get_public(client, token).status_code == 200


def test_success_is_not_a_failure(client, token, clock):
    assert {get_public(client, token).status_code for _ in range(11)} == {200}
    assert get_public(client, "wrong").status_code == 404


def test_failures_at_the_same_time(client, clock, monkeypatch):
    monkeypatch.setattr(links_api.failure_limit, "check", lambda *args: None)
    codes = [get_public(client, "wrong").status_code for _ in range(11)]
    assert codes == [404] * 10 + [429]


def test_limits_can_be_turned_off(client, token, clock, monkeypatch):
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", False)
    assert {get_public(client, "wrong").status_code for _ in range(12)} == {404}


# --- Logs ---


@pytest.fixture
def logs(monkeypatch, capsys):
    """Turn on JSON logs. Returns a function that reads the new lines."""
    root = logging.getLogger()
    level = root.level
    monkeypatch.setattr(settings, "LOG_FORMAT", "json")
    configure_logging()

    yield lambda: [json.loads(line) for line in capsys.readouterr().out.splitlines()]

    root.setLevel(level)
    for handler in root.handlers[:]:
        if isinstance(handler, AppHandler):
            root.removeHandler(handler)


def assert_no_token(output, token):
    for part in (token, *token.split(".")):
        assert part not in output


def test_access_is_logged_without_the_token(client, document, token, logs, caplog):
    logs()
    caplog.clear()
    wrong = with_last_changed(token)
    get_public(client, token)
    get_public(client, token, "/download")
    get_public(client, wrong)
    get_public(client, token, "/no/route")

    lines = logs()
    assert [
        (line["result"], line.get("document_id"))
        for line in lines
        if line["message"] == "Public link access"
    ] == [("ok", document["id"]), ("ok", document["id"]), ("not_found", None)]
    routes = [line["route"] for line in lines if line["logger"] == "app.access"]
    assert routes == [
        "/public/links/{token}",
        "/public/links/{token}/download",
        "/public/links/{token}",
        "(no route)",
    ]
    for output in (json.dumps(lines), caplog.text):
        assert_no_token(output, token)
        assert_no_token(output, wrong)


def test_errors_are_logged_without_the_token(
    client, token, logs, storage, redis_server, monkeypatch
):
    def fail(*args):
        raise RuntimeError(f"no luck with {token} and /public/links/{token}/download")

    monkeypatch.setattr(storage, "presigned_download_url", fail)
    redis_server.connected = False
    logs()

    response = get_public(client, token, "/download")

    assert response.status_code == 500
    assert response.headers["Cache-Control"] == "no-store"
    lines = logs()
    [error] = [line for line in lines if "exception" in line]
    assert "no luck with [REDACTED] and /public/links/[REDACTED]/download" in error["exception"]
    assert_no_token(json.dumps(lines) + response.text, token)
