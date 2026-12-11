"""Logging, middleware, health checks, startup and shutdown."""

import asyncio
import json
import logging
import threading
import time
import uuid
from datetime import datetime, timedelta

import pytest
from celery import Celery
from celery.exceptions import SoftTimeLimitExceeded
from celery.signals import before_task_publish
from docx import Document as new_docx
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from starlette.websockets import WebSocketDisconnect

from app.api import health
from app.api import search as search_api
from app.core import lifespan
from app.core import redis as redis_module
from app.core.config import (
    InsecureSettingsError,
    Settings,
    settings,
    validate_production_settings,
)
from app.core.logging import AppHandler, configure_logging, get_request_id, log_context
from app.db import session
from app.main import app, create_app
from app.services import extraction
from app.tasks.celery_app import (
    celery_app,
    forget_request_id,
    receive_request_id,
    separate_from_parent,
    set_database_timeout,
)
from tests.test_extraction import make_docx

EMAIL = "alice@example.com"
PASSWORD = "correct-horse-battery"


@pytest.fixture
def token(client):
    client.post("/auth/register", json={"email": EMAIL, "password": PASSWORD})
    response = client.post("/auth/login", data={"username": EMAIL, "password": PASSWORD})
    return response.json()["access_token"]


@pytest.fixture
def alice(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture(autouse=True)
def restore_state(monkeypatch):
    """Undo the effects of startup and shutdown."""
    monkeypatch.setattr(app.state, "shutting_down", False, raising=False)
    root = logging.getLogger()
    level = root.level
    yield
    root.setLevel(level)
    for handler in root.handlers[:]:
        if isinstance(handler, AppHandler):
            root.removeHandler(handler)


@pytest.fixture
def logs(monkeypatch, capsys):
    """Turn on JSON logs. Returns a function that reads the new lines."""
    monkeypatch.setattr(settings, "LOG_FORMAT", "json")
    configure_logging()

    def read():
        return [json.loads(line) for line in capsys.readouterr().out.splitlines()]

    return read


def access_lines(lines):
    return [line for line in lines if line["logger"] == "app.access"]


@pytest.fixture
def broken_search(monkeypatch):
    def fail(*args):
        raise RuntimeError("internal details")

    monkeypatch.setattr(search_api, "search_documents", fail)


# --- Log format ---


def test_json_fields(logs):
    logging.getLogger("test").info("hello\n%s", "world", extra={"number": 1})

    [line] = logs()
    timestamp = datetime.fromisoformat(line.pop("timestamp"))
    assert timestamp.utcoffset() == timedelta(0)
    assert line == {
        "level": "INFO", "logger": "test", "message": "hello\nworld", "number": 1,
    }


def test_json_has_the_context(logs):
    with log_context("request-1"):
        logging.getLogger("test").info("hello")
    logging.getLogger("test").info("hello")

    inside, outside = logs()
    assert inside["request_id"] == "request-1"
    assert "request_id" not in outside


def test_json_has_the_traceback(logs):
    try:
        raise ValueError("password=hunter2")
    except ValueError:
        logging.getLogger("test").exception("failed")

    [line] = logs()
    assert "Traceback" in line["exception"]
    assert "ValueError" in line["exception"]
    assert "hunter2" not in line["exception"]


def test_console_format(capsys):
    configure_logging()

    logging.getLogger("test").info("hello", extra={"number": 1})

    line = capsys.readouterr().out
    assert "INFO" in line and "test: hello  [number=1]" in line


def test_configuring_twice_does_not_repeat_lines(logs):
    configure_logging()

    logging.getLogger("test").info("hello")

    assert len(logs()) == 1


def test_log_level(logs, monkeypatch):
    monkeypatch.setattr(settings, "LOG_LEVEL", "WARNING")
    configure_logging()

    logging.getLogger("test").info("hidden")
    logging.getLogger("test").warning("shown")

    assert [line["message"] for line in logs()] == ["shown"]


# --- Redaction ---


@pytest.mark.parametrize(
    "message",
    [
        "http://localhost:9010/bucket/key?X-Amz-Signature=hunter2&other=1",
        "https://example.com/?code=hunter2",
        "/path?token=hunter2&page=2",
        "access_token=hunter2",
        "Authorization: Bearer hunter2",
        '{"password": "hunter2"}',
        "{'secret_key': 'hunter2'}",
        "redis://user:hunter2@localhost/0",
        "postgresql+psycopg://user:hunter2@localhost/db",
        "the secret is whsec_hunter2",
    ],
)
def test_secrets_in_messages(logs, message):
    logging.getLogger("test").info(message)
    logging.getLogger("test").info("%s", message)

    for line in logs():
        assert "hunter2" not in line["message"]
        assert "[REDACTED]" in line["message"]


def test_presigned_url_keeps_its_path(logs):
    logging.getLogger("test").info("Get http://host/bucket/key?X-Amz-Expires=300 now")

    assert logs()[0]["message"] == "Get http://host/bucket/key?[REDACTED] now"


@pytest.mark.parametrize(
    "key",
    [
        "password", "token", "secret", "Authorization",
        "access_key", "secret_key", "signature", "access_token",
    ],
)
def test_secrets_in_fields(logs, key):
    value = {"headers": [{key: "hunter2"}], "safe": "shown"}
    logging.getLogger("test").info("hi", extra={key: "hunter2", "details": value})

    [line] = logs()
    assert line[key] == "[REDACTED]"
    assert line["details"] == {"headers": [{key: "[REDACTED]"}], "safe": "shown"}
    assert value["headers"][0][key] == "hunter2"  # the original is unchanged


def test_no_secrets_in_the_logs_of_requests(client, logs, token, alice):
    client.post("/auth/login", data={"username": EMAIL, "password": "wrong-horse"})
    client.get(f"/auth/me?token={token}", headers=alice)

    lines = logs()
    assert len(access_lines(lines)) == 4  # two from the fixtures
    output = json.dumps(lines)
    assert PASSWORD not in output
    assert "wrong-horse" not in output
    assert token not in output


# --- Requests ---


def test_access_log(client, alice, logs):
    user_id = client.get("/auth/me", headers=alice).json()["id"]
    logs()
    document_id = uuid.uuid4()

    response = client.get(f"/documents/{document_id}?x=1", headers=alice)

    [line] = access_lines(logs())
    assert line["method"] == "GET"
    assert line["route"] == "/documents/{document_id}"
    assert line["status_code"] == 404
    assert line["duration_ms"] >= 0
    assert line["user_id"] == user_id
    assert line["request_id"] == response.headers["X-Request-ID"]
    assert str(document_id) not in json.dumps(line)


def test_access_log_without_a_route(client, logs):
    client.get("/some/unknown/path")

    [line] = access_lines(logs())
    assert (line["route"], line["status_code"]) == ("(no route)", 404)
    assert "user_id" not in line


def test_health_checks_are_not_logged(client, logs):
    client.get("/health")
    client.get("/health/ready")

    assert access_lines(logs()) == []


@pytest.mark.parametrize("request_id", ["abcd1234", "A-b_c.12", "x" * 64])
def test_valid_request_id_is_reused(client, request_id):
    response = client.get("/health", headers={"X-Request-ID": request_id})

    assert response.headers["X-Request-ID"] == request_id


@pytest.mark.parametrize(
    "request_id", ["short", "x" * 65, "has spaces", "new\tline12", "<script>", "é" * 8]
)
def test_invalid_request_id_is_replaced(client, request_id):
    headers = {b"X-Request-ID": request_id.encode("latin-1")}
    response = client.get("/health", headers=headers)

    assert uuid.UUID(response.headers["X-Request-ID"]).version == 4


def test_unhandled_error(client, alice, logs, broken_search):
    response = client.get("/search?q=apple", headers=alice)

    assert response.status_code == 500
    request_id = response.headers["X-Request-ID"]
    assert response.json() == {
        "detail": "Internal server error", "request_id": request_id,
    }
    lines = [line for line in logs() if line.get("request_id") == request_id]
    [error] = [line for line in lines if line["level"] == "ERROR"]
    assert "RuntimeError: internal details" in error["exception"]
    [access] = access_lines(lines)
    assert (access["route"], access["status_code"]) == ("/search", 500)


# --- Headers ---

ORIGIN = "https://app.example.com"


def test_security_headers(client, alice, broken_search):
    for path, code in [("/health", 200), ("/unknown", 404), ("/search?q=apple", 500)]:
        response = client.get(path, headers=alice)
        assert response.status_code == code
        assert response.headers["X-Content-Type-Options"] == "nosniff"
        assert response.headers["X-Frame-Options"] == "DENY"
        assert response.headers["Referrer-Policy"] == "no-referrer"


@pytest.mark.parametrize("origin", [ORIGIN, "https://other.example.com"])
def test_allowed_origin(client, origin):
    response = client.get("/health", headers={"Origin": origin})

    assert response.headers["Access-Control-Allow-Origin"] == origin
    exposed = response.headers["Access-Control-Expose-Headers"]
    for header in ("X-Request-ID", "X-Cache", "X-RateLimit-Remaining", "Retry-After"):
        assert header in exposed


def test_allowed_origin_can_read_errors(client, alice, broken_search):
    response = client.get("/search?q=apple", headers={**alice, "Origin": ORIGIN})

    assert response.status_code == 500
    assert response.headers["Access-Control-Allow-Origin"] == ORIGIN


def test_other_origin(client):
    response = client.get("/health", headers={"Origin": "https://evil.example.com"})

    assert "Access-Control-Allow-Origin" not in response.headers


@pytest.mark.parametrize(
    ("origin", "method", "code"),
    [
        (ORIGIN, "PATCH", 200),
        (ORIGIN, "PUT", 200),
        (ORIGIN, "TRACE", 400),
        ("https://evil.example.com", "PATCH", 400),
    ],
)
def test_preflight(client, origin, method, code):
    response = client.options(
        "/documents",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": method,
            "Access-Control-Request-Headers": "authorization, x-request-id",
        },
    )

    assert response.status_code == code
    allowed = response.headers.get("Access-Control-Allow-Origin")
    assert allowed == (origin if origin == ORIGIN else None)


# --- Request ids in the worker ---


def test_request_id_is_sent_with_tasks():
    headers = {}
    with log_context("request-1"):
        before_task_publish.send("process_document", headers=headers)
    assert headers == {"request_id": "request-1"}

    headers = {}
    before_task_publish.send("process_document", headers=headers)
    assert headers == {}


def test_worker_uses_the_request_id():
    class Task:
        class request:
            request_id = "request-1"

    receive_request_id(task=Task)
    assert get_request_id() == "request-1"
    forget_request_id()
    assert get_request_id() is None


# --- Health checks ---


@pytest.fixture
def postgres(monkeypatch):
    """Makes the Postgres check pass. Set postgres["error"] to make it fail."""
    state = {"error": None}

    def ping():
        if state["error"]:
            raise state["error"]

    monkeypatch.setattr(health, "ping_postgres", ping)
    return state


def fail_with(error):
    def fail(*args, **kwargs):
        raise error

    return fail


POSTGRES_ERROR = OperationalError("SELECT 1", {}, Exception("secret-host refused"))


def test_liveness_checks_nothing(
    client, postgres, redis_server, storage, monkeypatch
):
    postgres["error"] = POSTGRES_ERROR
    redis_server.connected = False
    monkeypatch.setattr(storage, "ping", fail_with(Exception()))
    monkeypatch.setattr(health, "run_check", fail_with(Exception()))

    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def get_readiness(client):
    response = client.get("/health/ready")
    assert "secret-host" not in response.text
    body = response.json()
    assert set(body) == {"status", "checks"}
    for name, check in body["checks"].items():
        extra = {"circuit"} if name == "redis" else set()
        assert set(check) == {"status", "latency_ms"} | extra
        assert check["latency_ms"] >= 0
    statuses = {name: check["status"] for name, check in body["checks"].items()}
    return response.status_code, body["status"], statuses


ALL_UP = {"postgres": "up", "redis": "up", "storage": "up"}


def test_ready(client, postgres):
    assert get_readiness(client) == (200, "ok", ALL_UP)


def test_postgres_down(client, postgres):
    postgres["error"] = POSTGRES_ERROR

    expected = {**ALL_UP, "postgres": "down"}
    assert get_readiness(client) == (503, "unavailable", expected)


def test_storage_down(client, postgres, storage, monkeypatch):
    monkeypatch.setattr(storage, "ping", fail_with(Exception("secret-host refused")))

    expected = {**ALL_UP, "storage": "down"}
    assert get_readiness(client) == (503, "unavailable", expected)


def test_redis_down(client, postgres, redis_server):
    redis_server.connected = False

    assert get_readiness(client) == (200, "degraded", {**ALL_UP, "redis": "down"})


def test_redis_and_postgres_down(client, postgres, redis_server):
    postgres["error"] = POSTGRES_ERROR
    redis_server.connected = False

    code, status, _ = get_readiness(client)
    assert (code, status) == (503, "unavailable")


def test_slow_check_is_down(client, postgres, storage, monkeypatch):
    monkeypatch.setattr(health, "CHECK_TIMEOUT_SECONDS", 0.05)
    answer = threading.Event()
    monkeypatch.setattr(storage, "ping", lambda: answer.wait(10))

    code, _, statuses = get_readiness(client)
    answer.set()  # lets the thread end

    assert code == 503
    assert statuses["storage"] == "down"


def test_shutting_down(client, postgres):
    app.state.shutting_down = True

    assert get_readiness(client) == (503, "shutting_down", {})
    assert client.get("/health").status_code == 200


# --- Startup and shutdown ---


class FakeEngine:
    def __init__(self):
        self.disposed = False

    def dispose(self):
        self.disposed = True


@pytest.fixture
def engine(monkeypatch):
    engine = FakeEngine()
    monkeypatch.setattr(lifespan, "engine", engine)
    return engine


def test_startup_and_shutdown(client, engine, logs):
    app.state.shutting_down = True

    with client:
        assert app.state.shutting_down is False
        assert not engine.disposed

    assert app.state.shutting_down is True
    assert engine.disposed
    messages = [line["message"] for line in logs()]
    assert messages[0] == "Started"
    assert [m for m in messages if m.startswith("Shutdown")] == [
        "Shutdown: started",
        "Shutdown: close WebSockets done",
        "Shutdown: close Redis done",
        "Shutdown: close database done",
        "Shutdown: finished",
    ]


def test_shutdown_closes_websockets(client, token, engine):
    with client:
        with client.websocket_connect("/ws/notifications") as websocket:
            websocket.send_json({"type": "auth", "token": token})
            assert websocket.receive_json()["type"] == "ready"

            client.portal.call(lifespan.shut_down, app)

            with pytest.raises(WebSocketDisconnect) as error:
                websocket.receive_json()
            assert error.value.code == 1001


def test_failing_step_does_not_stop_the_shutdown(client, engine, monkeypatch):
    monkeypatch.setattr(lifespan, "close_redis", fail_with(Exception()))

    with client:
        pass

    assert engine.disposed


def test_shutdown_does_not_hang(client, engine, monkeypatch):
    async def hang():
        await lifespan.asyncio.sleep(60)

    monkeypatch.setattr(settings, "SHUTDOWN_GRACE_SECONDS", 0.1)
    monkeypatch.setattr(lifespan.manager, "close_all", hang)
    start = time.monotonic()

    with client:
        pass

    assert time.monotonic() - start < 10


# --- Settings ---

SAFE = {
    "APP_ENV": "production",
    "DEBUG": False,
    "SECRET_KEY": "k9" * 20,
    "POSTGRES_PASSWORD": "a-strong-one",
    "REDIS_PASSWORD": "k9" * 8,
    "S3_ACCESS_KEY": "docuvault",
    "S3_SECRET_KEY": "a-strong-one",
    "METRICS_TOKEN": "k9" * 12,
}

UNSAFE = [
    ("DB_POOL_TIMEOUT_SECONDS", 25),
    ("SECRET_KEY", "k9k9k9k9"),
    ("SECRET_KEY", "changeme" * 5),
    ("SECRET_KEY", "my-secret-key-that-is-quite-long-really"),
    ("SECRET_KEY", "your-key-goes-here-your-key-goes-here"),
    ("SECRET_KEY", "replace-me-with-a-long-random-string"),
    ("DEBUG", True),
    ("POSTGRES_PASSWORD", "changeme"),
    ("S3_SECRET_KEY", "changeme"),
    ("S3_SECRET_KEY", "changeme-storage"),
    ("S3_SECRET_KEY", "ADMIN-PassWord-99"),
    ("S3_SECRET_KEY", ""),
    ("S3_SECRET_KEY", "q7w8e9"),
    ("S3_ACCESS_KEY", ""),
    ("S3_ACCESS_KEY", "minioadmin"),
    ("POSTGRES_PASSWORD", ""),
    ("REDIS_PASSWORD", ""),
    ("REDIS_PASSWORD", "k9k9k9k9"),
    ("REDIS_PASSWORD", "change-me-to-a-long-one"),
    ("POSTGRES_PASSWORD", "<put it here>"),
    ("POSTGRES_PASSWORD", "example-postgres"),
    ("POSTGRES_PASSWORD", "your-postgres-pw"),
    ("METRICS_TOKEN", None),
    ("METRICS_TOKEN", "k9" * 11),
    ("METRICS_TOKEN", "change-me-change-me-change-me"),
    ("ALGORITHM", "none"),
    ("ALGORITHM", "RS256"),
    ("WEBHOOK_ALLOW_PRIVATE_NETWORKS", True),
    ("RATE_LIMIT_ENABLED", False),
    ("REGISTRATION_INVITE_CODE", "k9k9k9"),
]


def make_settings(**values):
    return Settings(_env_file=None, **{**SAFE, **values})


def test_safe_production_settings():
    validate_production_settings(make_settings())


@pytest.mark.parametrize(("name", "value"), UNSAFE)
def test_unsafe_production_settings(name, value):
    with pytest.raises(InsecureSettingsError) as error:
        validate_production_settings(make_settings(**{name: value}))

    assert name in str(error.value)
    if isinstance(value, str) and value:
        assert value not in str(error.value)


@pytest.mark.parametrize(("name", "value"), UNSAFE)
def test_development_accepts_unsafe_settings(name, value):
    validate_production_settings(make_settings(APP_ENV="development", **{name: value}))


def test_all_problems_are_listed():
    unsafe = make_settings(SECRET_KEY="short", DEBUG=True)

    with pytest.raises(InsecureSettingsError, match="SECRET_KEY.*DEBUG"):
        validate_production_settings(unsafe)


def test_app_does_not_start_with_unsafe_settings(monkeypatch):
    monkeypatch.setattr(lifespan, "settings", make_settings(DEBUG=True))

    with pytest.raises(InsecureSettingsError, match="DEBUG"):
        with TestClient(app):
            pass


def test_invalid_settings_do_not_show_values():
    with pytest.raises(ValidationError) as error:
        make_settings(LOG_FORMAT="hunter2")

    assert "LOG_FORMAT" in str(error.value)
    assert "hunter2" not in str(error.value)


def test_settings_formats(monkeypatch):
    monkeypatch.setenv("CORS_ORIGINS", " https://a.com,https://b.com, ")
    monkeypatch.setenv("LOG_LEVEL", "debug")

    loaded = make_settings()

    assert loaded.CORS_ORIGINS == ["https://a.com", "https://b.com"]
    assert loaded.LOG_LEVEL == "DEBUG"
    monkeypatch.setenv("CORS_ORIGINS", "")
    assert make_settings().CORS_ORIGINS == []


# --- Worker (test_tasks.py and test_webhooks.py test what the tasks do) ---


def test_worker_settings():
    assert celery_app.conf.task_soft_time_limit == settings.CELERY_TASK_SOFT_TIME_LIMIT
    assert celery_app.conf.task_time_limit == settings.CELERY_TASK_TIME_LIMIT
    assert celery_app.conf.task_acks_late is True
    assert celery_app.conf.worker_prefetch_multiplier == 1
    assert celery_app.conf.worker_hijack_root_logger is False


def test_time_limit_is_not_mistaken_for_a_corrupt_file(monkeypatch):
    for name in ("PdfReader", "open_docx"):
        monkeypatch.setattr(extraction, name, fail_with(SoftTimeLimitExceeded()))

    # Before opening a DOCX file, we check that it's a zip file.
    docx = make_docx(new_docx())
    for data, content_type in ((b"data", extraction.PDF), (docx, extraction.DOCX)):
        with pytest.raises(SoftTimeLimitExceeded):
            extraction.extract_pages(data, content_type)


def test_worker_allows_slower_queries(monkeypatch):
    monkeypatch.setattr(session, "statement_timeout_ms", 15000)

    set_database_timeout()

    assert session.statement_timeout_ms == 60000


# --- Database timeouts ---


@pytest.mark.postgres
@pytest.mark.parametrize("milliseconds", [15000, 60000])
def test_statement_timeout(test_database_url, monkeypatch, milliseconds):
    monkeypatch.setattr(session, "statement_timeout_ms", milliseconds)
    engine = session.create_app_engine(test_database_url)
    try:
        with engine.connect() as connection:
            timeout = connection.scalar(text("SHOW statement_timeout"))
    finally:
        engine.dispose()

    assert timeout == {15000: "15s", 60000: "1min"}[milliseconds]
    assert engine.pool._timeout == 3


# --- Docs ---


@pytest.mark.parametrize(
    ("app_env", "enable_docs", "visible"),
    [
        ("development", None, True),
        ("development", False, False),
        ("production", None, False),
        ("production", True, True),
    ],
)
def test_docs_pages(monkeypatch, app_env, enable_docs, visible):
    monkeypatch.setattr(settings, "APP_ENV", app_env)
    monkeypatch.setattr(settings, "ENABLE_DOCS", enable_docs)
    client = TestClient(create_app())

    for path in ("/docs", "/redoc", "/openapi.json", "/demo"):
        assert client.get(path).status_code == (200 if visible else 404)
    assert client.get("/health").status_code == 200


# --- Readiness cache ---


def test_readiness_is_cached(client, postgres, monkeypatch):
    clock = {"now": 100.0}
    monkeypatch.setattr(health.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(settings, "READINESS_CACHE_SECONDS", 3)
    cache = health.ReadinessCache()
    readiness = [
        health.Readiness(status="ok", checks={}),
        health.Readiness(status="unavailable", checks={}),
    ]

    async def check():
        return readiness.pop(0)

    def get():
        return asyncio.run(cache.get(check)).status

    assert get() == "ok"
    clock["now"] += 2.9
    assert get() == "ok"
    clock["now"] += 0.2
    assert get() == "unavailable"
    assert get() == "unavailable"


def test_cached_readiness_keeps_the_status_code(client, postgres, monkeypatch):
    monkeypatch.setattr(settings, "READINESS_CACHE_SECONDS", 1000)
    postgres["error"] = POSTGRES_ERROR
    assert client.get("/health/ready").status_code == 503
    postgres["error"] = None
    monkeypatch.setattr(health, "run_check", fail_with(Exception()))

    assert client.get("/health/ready").status_code == 503
    assert client.get("/health").status_code == 200


# --- Redis password ---

settings_at_start = settings.model_copy()


@pytest.mark.parametrize(
    ("url", "password", "expected"),
    [
        ("redis://host:6380/0", "", "redis://host:6380/0"),
        ("redis://host:6380/0", "abc", "redis://:abc@host:6380/0"),
        ("redis://host", "abc", "redis://:abc@host"),
        ("rediss://host:6380/1?a=b", "abc", "rediss://:abc@host:6380/1?a=b"),
        ("redis://:@host:6380/0", "abc", "redis://:abc@host:6380/0"),
        ("redis://user@host:6380/0", "abc", "redis://user:abc@host:6380/0"),
        # The password in the URL wins.
        ("redis://:own@host:6380/0", "abc", "redis://:own@host:6380/0"),
        ("redis://host:6380/0", "a@b:c/d#e%?", "redis://:a%40b%3Ac%2Fd%23e%25%3F@host:6380/0"),
    ],
)
def test_redis_urls(url, password, expected):
    loaded = make_settings(REDIS_URL=url, REDIS_CACHE_URL=url, REDIS_PASSWORD=password)

    assert loaded.redis_url == loaded.redis_cache_url == expected


def test_password_is_used_everywhere(monkeypatch):
    password = "a@b:c/d#e%?"
    monkeypatch.setattr(settings, "REDIS_PASSWORD", password)
    monkeypatch.setattr(settings, "REDIS_URL", "redis://host:6380/0")
    monkeypatch.setattr(settings, "REDIS_CACHE_URL", "redis://host:6380/1")

    for client, database in (
        (redis_module.get_redis.__wrapped__(), 1),
        (redis_module.get_broker_redis.__wrapped__(), 0),
        (redis_module.create_subscriber(), 1),
    ):
        options = client.connection_pool.connection_kwargs
        assert (options["password"], options["db"]) == (password, database)
        assert (options["host"], options["port"]) == ("host", 6380)

    # Celery reads the URL itself.
    queue = Celery(broker=settings.redis_url, backend=settings.redis_url)
    assert queue.connection().password == password
    assert queue.backend.connparams["password"] == password
    assert celery_app.conf.broker_url == settings_at_start.redis_url
    assert celery_app.conf.result_backend == settings_at_start.redis_url


# --- Time limits of the worker ---


def test_task_must_be_killed_before_it_counts_as_stuck():
    make_settings(CELERY_TASK_TIME_LIMIT=899, OCR_ENABLED=False)
    make_settings(CELERY_TASK_TIME_LIMIT=659, OCR_ENABLED=True)

    for limit, ocr in ((900, False), (660, True)):
        with pytest.raises(ValidationError, match="CELERY_TASK_TIME_LIMIT"):
            make_settings(CELERY_TASK_TIME_LIMIT=limit, OCR_ENABLED=ocr)


def test_child_processes_get_their_own_connections(monkeypatch):
    calls = []
    monkeypatch.setattr(session.engine, "dispose", lambda **kwargs: calls.append(kwargs))

    separate_from_parent()

    assert calls == [{"close": False}]  # they are still in use by the parent
