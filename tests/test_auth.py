import pytest

from app.core import rate_limit
from app.core.config import settings

EMAIL = "alice@example.com"
PASSWORD = "correct-password"


def register(client, email=EMAIL, password=PASSWORD):
    return client.post("/auth/register", json={"email": email, "password": password})


def login(client, email=EMAIL, password=PASSWORD):
    return client.post("/auth/login", data={"username": email, "password": password})


def get_me(client, token):
    return client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})


def assert_unauthorized(response):
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"


def test_register_success(client):
    response = register(client, email="Alice@Example.com")

    assert response.status_code == 201
    body = response.json()
    assert set(body) == {"id", "email", "role", "created_at"}
    assert body["email"] == EMAIL
    assert body["role"] == "user"


def test_register_duplicate_email(client):
    register(client)

    assert register(client, email=EMAIL.upper()).status_code == 409


def test_register_short_password(client):
    assert register(client, password="short").status_code == 422


def test_login_success(client):
    register(client)

    response = login(client)

    assert response.status_code == 200
    assert response.json()["access_token"]
    assert response.json()["token_type"] == "bearer"


def test_login_wrong_password_matches_unknown_email(client):
    register(client)

    wrong_password = login(client, password="wrong-password")
    unknown_email = login(client, email="nobody@example.com")

    assert_unauthorized(wrong_password)
    assert_unauthorized(unknown_email)
    assert wrong_password.json() == unknown_email.json()


def test_me_with_valid_token(client):
    user = register(client).json()
    token = login(client).json()["access_token"]

    response = get_me(client, token)

    assert response.status_code == 200
    assert response.json() == user


def test_me_without_token(client):
    assert_unauthorized(client.get("/auth/me"))


def test_me_with_garbage_token(client):
    assert_unauthorized(get_me(client, "garbage"))


def test_me_with_expired_token(client, monkeypatch):
    register(client)
    monkeypatch.setattr(settings, "ACCESS_TOKEN_EXPIRE_MINUTES", -1)
    token = login(client).json()["access_token"]

    assert_unauthorized(get_me(client, token))


# --- Invalid input ---


@pytest.mark.parametrize("field", ["username", "password"])
def test_login_with_nul(client, field):
    data = {"username": EMAIL, "password": PASSWORD, field: "a\x00b"}

    assert client.post("/auth/login", data=data).status_code == 422


@pytest.mark.parametrize("field", ["email", "password"])
@pytest.mark.parametrize("bad", ["\\u0000", "\\ud800"])
def test_register_with_invalid_text(client, field, bad):
    values = {"email": EMAIL, "password": PASSWORD}
    values[field] = bad + values[field]
    body = "{" + ",".join(f'"{name}": "{value}"' for name, value in values.items()) + "}"

    response = client.post(
        "/auth/register", content=body, headers={"Content-Type": "application/json"}
    )

    assert response.status_code == 422


@pytest.mark.parametrize("bad", ["\\u0000", "\\ud800"])
def test_other_fields_with_invalid_text(client, bad):
    register(client)
    headers = {
        "Authorization": f"Bearer {login(client).json()['access_token']}",
        "Content-Type": "application/json",
    }
    files = {"file": ("a.txt", b"hello", "text/plain")}
    auth = {"Authorization": headers["Authorization"]}
    document = client.post("/documents", headers=auth, files=files).json()

    for method, path, body in [
        ("PATCH", f"/documents/{document['id']}", f'{{"filename": "a{bad}b"}}'),
        (
            "POST",
            f"/documents/{document['id']}/shares",
            f'{{"email": "a{bad}@example.com", "permission": "view"}}',
        ),
        ("POST", "/webhooks", f'{{"url": "https://example.com/{bad}"}}'),
    ]:
        response = client.request(method, path, content=body, headers=headers)
        assert response.status_code == 422, path
    assert client.get("/search?q=ab%00", headers=auth).status_code == 422


@pytest.mark.parametrize(
    "path", ["/documents?", "/documents/shared-with-me?", "/activity?", "/search?q=abc&"]
)
def test_huge_offset(client, path):
    register(client)
    headers = {"Authorization": f"Bearer {login(client).json()['access_token']}"}

    for offset in (100_001, 2**63, 10**30):
        assert client.get(f"{path}offset={offset}", headers=headers).status_code == 422


@pytest.mark.parametrize("time", ["0001-01-01T00:00:00%2B14:00", "9999-12-31T23:00:00-10:00"])
def test_activity_with_extreme_times(client, time):
    register(client)
    headers = {"Authorization": f"Bearer {login(client).json()['access_token']}"}

    assert client.get(f"/activity?since={time}", headers=headers).status_code == 422


def test_validation_errors_do_not_repeat_the_values(client):
    responses = [
        register(client, password="hunter2"),
        register(client, email="hunter2@hunter2,com"),
        client.post("/auth/register", json={"password": "hunter2-hunter2"}),
        client.post("/auth/login", data={"password": "hunter2"}),
    ]

    for response in responses:
        assert response.status_code == 422
        assert "hunter2" not in response.text
        for error in response.json()["detail"]:
            assert set(error) == {"type", "loc", "msg"}
    assert responses[0].json()["detail"][0]["loc"] == ["body", "password"]


# --- Invite code ---

INVITE_CODE = "open-sesame-42"


def register_with_code(client, **values):
    data = {"email": EMAIL, "password": PASSWORD, **values}
    return client.post("/auth/register", json=data)


def test_no_invite_code_needed(client):
    assert client.get("/auth/registration").json() == {"invite_code_required": False}
    assert register_with_code(client, invite_code="anything").status_code == 201


@pytest.mark.parametrize("code", [INVITE_CODE, f" {INVITE_CODE}\n"])
def test_right_invite_code(client, monkeypatch, code):
    monkeypatch.setattr(settings, "REGISTRATION_INVITE_CODE", INVITE_CODE)

    response = client.get("/auth/registration")

    assert response.json() == {"invite_code_required": True}
    assert register_with_code(client, invite_code=code).status_code == 201


@pytest.mark.parametrize("email", [EMAIL, "registered@example.com"])
@pytest.mark.parametrize(
    "values",
    [{}, *({"invite_code": code} for code in (None, "", "wrong", "\u00e9", INVITE_CODE.upper()))],
)
def test_wrong_invite_code(client, monkeypatch, values, email):
    register(client, "registered@example.com")
    monkeypatch.setattr(settings, "REGISTRATION_INVITE_CODE", INVITE_CODE)

    response = register_with_code(client, email=email, **values)

    # The same for registered emails
    assert response.status_code == 403
    assert response.json() == {"detail": "Invalid invite code"}
    assert login(client).status_code == 401


def test_guessing_invite_codes_is_limited(client, monkeypatch):
    monkeypatch.setattr(settings, "REGISTRATION_INVITE_CODE", INVITE_CODE)
    monkeypatch.setattr(settings, "AUTH_RATE_LIMIT", 2)

    codes = ["wrong", "wrong", INVITE_CODE]
    responses = [register_with_code(client, invite_code=code) for code in codes]

    assert [response.status_code for response in responses] == [403, 403, 429]


# --- Failed logins per account ---


@pytest.fixture
def account_limit(monkeypatch):
    monkeypatch.setattr(settings, "AUTH_RATE_LIMIT", 1000)
    monkeypatch.setattr(settings, "LOGIN_ACCOUNT_MAX_FAILURES", 3)
    clock = {"now": 9000.0}  # the start of a window
    monkeypatch.setattr(rate_limit, "current_time", lambda: clock["now"])
    return clock


def fail_logins(client, count, email=EMAIL):
    return [login(client, email, "wrong-password").status_code for _ in range(count)]


@pytest.mark.parametrize("redis_up", [True, False], ids=["redis", "no redis"])
@pytest.mark.parametrize("email", [EMAIL, "unknown@example.com"])
def test_account_is_locked(client, account_limit, redis_server, email, redis_up):
    register(client)
    redis_server.connected = redis_up

    assert fail_logins(client, 4, email) == [401, 401, 401, 429]
    # However it's written, and even with the right password
    response = login(client, f" {email.upper()} ")
    assert response.status_code == 429
    assert response.headers["Retry-After"] == "900"
    assert response.json() == {"detail": "Too many requests, try again later"}
    assert fail_logins(client, 1, "other@example.com") == [401]

    account_limit["now"] += 900
    assert login(client, email).status_code == (200 if email == EMAIL else 401)


@pytest.mark.parametrize("redis_up", [True, False], ids=["redis", "no redis"])
def test_successful_login_resets_the_failures(
    client, account_limit, redis_server, redis_up
):
    register(client)
    redis_server.connected = redis_up

    for _ in range(3):
        assert fail_logins(client, 2) == [401, 401]
        assert login(client).status_code == 200


def test_redis_does_not_know_the_email(client, account_limit, redis_client):
    fail_logins(client, 1)

    keys = [key for key in redis_client.keys() if "login_account" in key]
    assert len(keys) == 1
    assert EMAIL not in " ".join(redis_client.keys())
    assert 0 < redis_client.ttl(keys[0]) <= 900


def test_account_limit_can_be_turned_off(client, account_limit, monkeypatch):
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", False)

    assert fail_logins(client, 5) == [401] * 5
