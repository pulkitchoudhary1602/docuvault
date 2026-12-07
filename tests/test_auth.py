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
