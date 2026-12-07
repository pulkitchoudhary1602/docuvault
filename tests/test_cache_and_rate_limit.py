import uuid

import pytest
from fastapi.testclient import TestClient

from app.api import search as search_api
from app.core import rate_limit
from app.core.config import settings
from app.main import app
from app.schemas.search import SearchDocument

PASSWORD = "correct-password"


def login(client, email="alice@example.com", password=PASSWORD):
    return client.post("/auth/login", data={"username": email, "password": password})


def auth_headers(client, email):
    client.post("/auth/register", json={"email": email, "password": PASSWORD})
    token = login(client, email).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def alice(client):
    return auth_headers(client, "alice@example.com")


@pytest.fixture
def bob(client):
    return auth_headers(client, "bob@example.com")


@pytest.fixture
def clock(monkeypatch):
    """The limiter's time, at the start of a window. Change it with clock["now"]."""
    time = {"now": 6000.0}
    monkeypatch.setattr(rate_limit, "current_time", lambda: time["now"])
    return time


@pytest.fixture(autouse=True)
def searches(monkeypatch):
    """Replaces the real search (which needs Postgres), and collects the calls."""
    calls = []

    def fake_search(db, user, q, limit, offset, scope):
        calls.append((user.email, q, limit, offset))
        result = SearchDocument(
            document_id=uuid.uuid4(),
            filename=f"{user.email}.txt",
            filename_highlighted=f"{user.email}.txt",
            status="ready",
            matched_in=["content"],
            content_type="text/plain",
            access="owner",
            match_count=1,
            best_score=0.5,
            hits=[],
        )
        return [result], 1

    monkeypatch.setattr(search_api, "search_documents", fake_search)
    return calls


def search(client, headers, q="apple", **params):
    return client.get("/search", headers=headers, params={"q": q, **params})


def upload(client, headers, name="notes.txt"):
    return client.post(
        "/documents", headers=headers, files={"file": (name, b"hello", "text/plain")}
    )


# --- Cache ---


def test_second_search_is_a_hit(client, alice, searches):
    first = search(client, alice)
    second = search(client, alice)

    assert first.status_code == second.status_code == 200
    assert first.headers["X-Cache"] == "MISS"
    assert second.headers["X-Cache"] == "HIT"
    assert first.json() == second.json()
    assert len(searches) == 1


def test_case_and_spaces_share_a_result(client, alice):
    search(client, alice, q="red apple")

    response = search(client, alice, q="Red   APPLE")

    assert response.headers["X-Cache"] == "HIT"
    assert response.json()["query"] == "Red   APPLE"


@pytest.mark.parametrize("params", [{"q": "pear"}, {"offset": 1}, {"limit": 5}])
def test_different_params_are_cached_separately(client, alice, searches, params):
    search(client, alice)

    assert search(client, alice, **params).headers["X-Cache"] == "MISS"
    assert len(searches) == 2


def test_uploading_invalidates_the_cache(client, alice):
    search(client, alice)
    assert upload(client, alice).status_code == 201

    assert search(client, alice).headers["X-Cache"] == "MISS"


def test_deleting_a_document_invalidates_the_cache(client, alice):
    document_id = upload(client, alice).json()["id"]
    search(client, alice)
    assert search(client, alice).headers["X-Cache"] == "HIT"

    client.delete(f"/documents/{document_id}", headers=alice)

    assert search(client, alice).headers["X-Cache"] == "MISS"


def test_result_of_a_search_during_a_change_is_not_reused(
    client, alice, redis_client, monkeypatch
):
    user_id = client.get("/auth/me", headers=alice).json()["id"]
    fake_search = search_api.search_documents

    def search_while_documents_change(*args):
        result = fake_search(*args)
        redis_client.incr(f"search_version:{user_id}")
        return result

    monkeypatch.setattr(search_api, "search_documents", search_while_documents_change)
    search(client, alice)

    assert search(client, alice).headers["X-Cache"] == "MISS"


def test_cache_entry_expires(client, alice, redis_client):
    search(client, alice)

    [key] = redis_client.keys("search:*")
    assert 0 < redis_client.ttl(key) <= settings.SEARCH_CACHE_TTL_SECONDS


def test_unreadable_cache_entry_is_a_miss(client, alice, redis_client):
    search(client, alice)
    [key] = redis_client.keys("search:*")
    redis_client.set(key, '{"old": "format"}')

    assert search(client, alice).headers["X-Cache"] == "MISS"


def test_users_never_share_results(client, alice, bob):
    search(client, alice)

    response = search(client, bob)

    assert response.headers["X-Cache"] == "MISS"
    assert response.json()["results"][0]["filename"] == "bob@example.com.txt"


# --- Cache of shared documents ---


@pytest.fixture
def shared_url(client, alice, bob):
    """The URL of a document that Alice shares with Bob."""
    url = f"/documents/{upload(client, alice).json()['id']}"
    set_permission(client, alice, url, "view")
    return url


def set_permission(client, headers, url, permission):
    body = {"email": "bob@example.com", "permission": permission}
    response = client.post(f"{url}/shares", headers=headers, json=body)
    assert response.status_code in (200, 201)


def fill_cache(client, *users):
    for headers in users:
        search(client, headers)
        assert search(client, headers).headers["X-Cache"] == "HIT"


def test_sharing_invalidates_the_grantees_cache(client, alice, bob):
    url = f"/documents/{upload(client, alice).json()['id']}"
    fill_cache(client, alice, bob)

    set_permission(client, alice, url, "view")

    assert search(client, bob).headers["X-Cache"] == "MISS"
    assert search(client, alice).headers["X-Cache"] == "HIT"  # nothing changed for her


def test_changing_a_share_invalidates_the_grantees_cache(
    client, alice, bob, shared_url
):
    fill_cache(client, bob)

    set_permission(client, alice, shared_url, "edit")

    assert search(client, bob).headers["X-Cache"] == "MISS"


def test_revoking_invalidates_the_grantees_cache(client, alice, bob, shared_url):
    bob_id = client.get("/auth/me", headers=bob).json()["id"]
    fill_cache(client, bob)

    response = client.delete(f"{shared_url}/shares/{bob_id}", headers=alice)

    assert response.status_code == 204
    assert search(client, bob).headers["X-Cache"] == "MISS"


def test_deleting_invalidates_everyones_cache(client, alice, bob, shared_url):
    fill_cache(client, alice, bob)

    assert client.delete(shared_url, headers=alice).status_code == 204

    assert search(client, alice).headers["X-Cache"] == "MISS"
    assert search(client, bob).headers["X-Cache"] == "MISS"


def test_renaming_invalidates_everyones_cache(client, alice, bob, shared_url):
    fill_cache(client, alice, bob)

    response = client.patch(shared_url, headers=alice, json={"filename": "new.txt"})

    assert response.status_code == 200
    assert search(client, alice).headers["X-Cache"] == "MISS"
    assert search(client, bob).headers["X-Cache"] == "MISS"


# --- Rate limit ---


def test_search_limit(client, alice, clock, monkeypatch):
    monkeypatch.setattr(settings, "SEARCH_RATE_LIMIT", 2)
    clock["now"] = 6010.0

    responses = [search(client, alice) for _ in range(3)]

    assert [r.status_code for r in responses] == [200, 200, 429]
    assert [r.headers["X-RateLimit-Remaining"] for r in responses] == ["1", "0", "0"]
    for response in responses:
        assert response.headers["X-RateLimit-Limit"] == "2"
        assert response.headers["X-RateLimit-Reset"] == "6060"
    assert responses[2].headers["Retry-After"] == "50"
    assert "Too many requests" in responses[2].json()["detail"]
    assert "Retry-After" not in responses[0].headers


def test_upload_limit(client, alice, clock, storage, monkeypatch):
    monkeypatch.setattr(settings, "UPLOAD_RATE_LIMIT", 1)

    assert upload(client, alice).status_code == 201
    assert upload(client, alice).status_code == 429
    assert len(storage.files) == 1


def test_limits_are_per_user(client, alice, bob, clock, monkeypatch):
    monkeypatch.setattr(settings, "SEARCH_RATE_LIMIT", 1)
    search(client, alice)
    assert search(client, alice).status_code == 429

    assert search(client, bob).status_code == 200


def test_limits_are_per_endpoint(client, alice, clock, monkeypatch):
    monkeypatch.setattr(settings, "SEARCH_RATE_LIMIT", 1)
    search(client, alice)
    assert search(client, alice).status_code == 429

    assert upload(client, alice).status_code == 201


def test_login_limit_is_per_ip(client, clock, monkeypatch):
    monkeypatch.setattr(settings, "AUTH_RATE_LIMIT", 2)
    other_ip = TestClient(app, client=("10.0.0.2", 1234))

    # Trying a different email each time doesn't help.
    codes = [login(client, f"{n}@example.com").status_code for n in range(3)]

    assert codes == [401, 401, 429]
    assert login(other_ip).status_code == 401


def test_register_limit(client, clock, monkeypatch):
    monkeypatch.setattr(settings, "AUTH_RATE_LIMIT", 1)
    body = {"email": "a@example.com", "password": PASSWORD}

    assert client.post("/auth/register", json=body).status_code == 201
    assert client.post("/auth/register", json=body).status_code == 429


def test_error_responses_have_headers(client, alice, clock):
    for response, code in [
        (login(client, password="wrong-password"), 401),
        (upload(client, alice, name="virus.exe"), 415),
        (search(client, alice, q="a"), 422),
    ]:
        assert response.status_code == code
        assert "X-RateLimit-Remaining" in response.headers


def test_new_window_resets_the_count(client, alice, clock, monkeypatch):
    monkeypatch.setattr(settings, "SEARCH_RATE_LIMIT", 1)
    assert search(client, alice).status_code == 200
    clock["now"] = 6059.9
    blocked = search(client, alice)
    assert blocked.status_code == 429
    assert blocked.headers["Retry-After"] == "1"

    clock["now"] = 6060.0

    assert search(client, alice).status_code == 200


def test_counters_expire(client, alice, redis_client):
    search(client, alice)

    keys = redis_client.keys("ratelimit:*")
    assert len(keys) >= 3  # register, login and search
    for key in keys:
        assert 0 < redis_client.ttl(key) <= settings.RATE_LIMIT_WINDOW_SECONDS


def test_rate_limit_can_be_disabled(client, alice, monkeypatch):
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", False)
    monkeypatch.setattr(settings, "SEARCH_RATE_LIMIT", 1)

    responses = [search(client, alice) for _ in range(3)]

    assert [r.status_code for r in responses] == [200, 200, 200]
    assert "X-RateLimit-Limit" not in responses[0].headers


# --- Redis is down ---


def test_search_works_without_redis(client, alice, redis_server, searches, monkeypatch):
    monkeypatch.setattr(settings, "SEARCH_RATE_LIMIT", 1)
    redis_server.connected = False

    for _ in range(2):
        response = search(client, alice)
        assert response.status_code == 200
        assert response.headers["X-Cache"] == "BYPASS"
        assert response.json()["total"] == 1
    assert len(searches) == 2


def test_everything_else_works_without_redis(client, redis_server):
    redis_server.connected = False

    headers = auth_headers(client, "alice@example.com")  # registers and logs in
    uploaded = upload(client, headers)
    assert uploaded.status_code == 201
    url = f"/documents/{uploaded.json()['id']}"
    auth_headers(client, "bob@example.com")
    set_permission(client, headers, url, "view")
    renamed = client.patch(url, headers=headers, json={"filename": "new.txt"})
    assert renamed.status_code == 200
    assert client.delete(url, headers=headers).status_code == 204
