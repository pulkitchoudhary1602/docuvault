"""What happens when Postgres or Redis doesn't refuse connections, but never answers."""

import asyncio
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
import uvicorn
from celery import Celery
from kombu.exceptions import OperationalError as BrokerError
from sqlalchemy import delete, text
from sqlalchemy.exc import (
    InterfaceError,
    OperationalError,
    ProgrammingError,
    TimeoutError as PoolTimeoutError,
)
from sqlalchemy.orm import Session, sessionmaker

from app.api import documents as documents_api
from app.api import health
from app.core import request_slots
from app.core.config import settings
from app.core.deadline import run_with_deadline
from app.core.security import create_access_token
from app.db import session as session_module
from app.db.session import create_app_engine, get_db
from app.main import app
from app.models import AuditEvent, User
from app.services import state_metrics
from app.tasks.celery_app import celery_app
from app.tasks.documents import process_document
from tests.freezable_proxy import FreezableProxy
from tests.test_documents import alice, upload  # noqa: F401

FREEZE_SECONDS = 8


@pytest.fixture
def proxy(test_database_url):
    proxy = FreezableProxy((test_database_url.host, test_database_url.port))
    yield proxy
    proxy.close()


@pytest.fixture
def engine(proxy, test_database_url, postgres_engine):
    """The app's own engine, but with the proxy in between."""
    url = test_database_url.set(host="127.0.0.1", port=proxy.port)
    engine = create_app_engine(url)
    yield engine
    proxy.thaw()
    engine.dispose()


@pytest.fixture
def use_engine(client, engine, monkeypatch):
    """Makes the API use it."""
    make_session = sessionmaker(bind=engine)

    def get_test_db():
        db = make_session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = get_test_db  # "client" has set the others
    monkeypatch.setattr(health, "engine", engine)


@pytest.fixture
def server(use_engine, monkeypatch):
    """The API in a real server, so that requests run at the same time."""
    # A new one, because it can't be used in several event loops.
    slots = asyncio.Semaphore(settings.MAX_CONCURRENT_REQUESTS)
    monkeypatch.setattr(request_slots, "slots", slots)
    server = uvicorn.Server(
        uvicorn.Config(app, port=0, lifespan="off", log_config=None, access_log=False)
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.01)
    yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    server.should_exit = True
    thread.join(20)


@pytest.fixture
def headers(postgres_engine):
    with Session(postgres_engine) as db:
        user = User(email=f"{uuid.uuid4()}@example.com", password_hash="x")
        db.add(user)
        db.commit()
        id = user.id
    yield {"Authorization": f"Bearer {create_access_token(id)}"}
    with Session(postgres_engine) as db:
        db.execute(delete(AuditEvent).where(AuditEvent.actor_user_id == id))
        db.execute(delete(User).where(User.id == id))
        db.commit()


@pytest.mark.postgres
def test_database_hangs(server, headers, proxy):
    def get(path="/documents", timeout=60):
        start = time.monotonic()
        try:
            status = httpx.get(server + path, headers=headers, timeout=timeout).status_code
        except httpx.TimeoutException:
            status = None
        return status, time.monotonic() - start

    results = []  # when it was sent, the status and the seconds
    stop = threading.Event()

    def keep_sending():
        while not stop.is_set():
            threads.submit(lambda: results.append((time.monotonic(), *get())))
            time.sleep(0.05)

    assert get()[0] == 200
    with ThreadPoolExecutor(500) as threads:
        try:
            threads.submit(keep_sending)  # until the end, like users who don't give up
            time.sleep(1)
            proxy.freeze()
            time.sleep(FREEZE_SECONDS)
            assert get("/health", 2)[0] == 200
            ready = get("/health/ready", 10)
        finally:
            proxy.thaw()
        thawed_at = time.monotonic()
        while (status := get(timeout=2)[0]) != 200 and time.monotonic() < thawed_at + 60:
            time.sleep(0.2)
        recovery = time.monotonic() - thawed_at
        stop.set()

    assert status == 200 and recovery < 10
    assert {status for _, status, _ in results} == {200, 503}
    seconds = sorted(seconds for _, _, seconds in results)
    assert seconds[int(len(seconds) * 0.95)] < 12
    # A query that was running when it happened may take as long as a slow one.
    assert seconds[-1] < 20
    assert ready[0] == 503 and ready[1] < 8


@pytest.mark.postgres
def test_running_query_gives_up(engine, proxy, monkeypatch):
    monkeypatch.setattr(session_module, "statement_timeout_ms", 500)
    monkeypatch.setattr(session_module, "GRACE_SECONDS", 0.5)
    with engine.connect() as connection:
        connection.execute(text("SELECT 1"))
        proxy.freeze()
        start = time.monotonic()
        with pytest.raises(OperationalError) as error:
            connection.execute(text("SELECT 1"))
        assert time.monotonic() - start < 4
        assert error.value.connection_invalidated
    proxy.thaw()

    with engine.connect() as connection:
        assert connection.scalar(text("SELECT 1")) == 1


@pytest.mark.postgres
def test_slow_query_is_stopped_by_postgres(engine, monkeypatch):
    monkeypatch.setattr(session_module, "statement_timeout_ms", 200)
    with engine.connect() as connection:
        with pytest.raises(OperationalError) as error:
            connection.execute(text("SELECT pg_sleep(10)"))

        assert not error.value.connection_invalidated  # it can still be used


@pytest.mark.postgres
def test_no_connection_waits_for_the_queue(client, use_engine, engine, headers, monkeypatch):
    in_use = []
    monkeypatch.setattr(
        process_document, "delay", lambda id: in_use.append(engine.pool.checkedout())
    )

    response = upload(client, headers)

    assert response.status_code == 201
    assert in_use == [0]


# --- Errors ---


@pytest.mark.parametrize(
    "error",
    [
        OperationalError("SELECT secret", {}, Exception("secret-host refused")),
        InterfaceError("SELECT secret", {}, Exception("secret-host closed")),
        PoolTimeoutError("secret pool"),
    ],
)
def test_database_error(client, alice, monkeypatch, caplog, error):  # noqa: F811
    def fail(*args):
        raise error

    monkeypatch.setattr(documents_api.document_service, "list_documents", fail)

    response = client.get("/documents", headers=alice)

    assert response.status_code == 503
    assert response.json() == {"detail": "The database is unavailable, try again later"}
    assert int(response.headers["Retry-After"]) > 0
    assert "Database failed" in caplog.text
    assert "secret" not in caplog.text


def test_bug_is_still_500(client, alice, monkeypatch):  # noqa: F811
    def fail(*args):
        raise ProgrammingError("SELECT secret", {}, Exception("wrong query"))

    monkeypatch.setattr(documents_api.document_service, "list_documents", fail)

    response = client.get("/documents", headers=alice)

    assert response.status_code == 500
    assert "secret" not in response.text


def test_too_many_requests_at_once(client, alice, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "REQUEST_QUEUE_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(request_slots, "slots", asyncio.Semaphore(0))

    response = client.get("/documents", headers=alice)

    assert response.status_code == 503
    assert response.json() == {"detail": "Too busy, try again later"}
    assert int(response.headers["Retry-After"]) > 0
    for path in ("/health", "/metrics"):
        assert client.get(path).status_code == 200


def test_slots_are_given_back(client, alice, monkeypatch):  # noqa: F811
    slots = asyncio.Semaphore(1)
    monkeypatch.setattr(request_slots, "slots", slots)

    assert client.get("/documents", headers=alice).status_code == 200
    assert client.get("/documents").status_code == 401
    assert client.get("/documents?limit=-1", headers=alice).status_code == 422
    assert not slots.locked()


# --- Metrics and readiness ---


def test_metrics_do_not_wait_for_the_database(client, monkeypatch):
    answer = threading.Event()
    monkeypatch.setattr(state_metrics, "LOOKUP_SECONDS", 0.05)
    monkeypatch.setattr(state_metrics, "STATUS_CACHE_SECONDS", 0)
    monkeypatch.setattr(state_metrics, "count_statuses", lambda db: answer.wait(10))
    try:
        for _ in range(5):
            start = time.monotonic()
            response = client.get("/metrics")
            assert time.monotonic() - start < 2
            assert response.status_code == 200
            assert "documents_in_status{" not in response.text
            assert "celery_queue_length 0.0" in response.text
    finally:
        answer.set()


def test_hung_check_does_not_affect_the_others(client, storage, monkeypatch):
    answer = threading.Event()
    monkeypatch.setattr(health, "ping_postgres", lambda: answer.wait(10))
    monkeypatch.setattr(health, "CHECK_TIMEOUT_SECONDS", 0.2)
    try:
        for _ in range(10):  # more often than there are threads
            checks = client.get("/health/ready").json()["checks"]
            assert {name: check["status"] for name, check in checks.items()} == {
                "postgres": "down",
                "redis": "up",
                "storage": "up",
            }
    finally:
        answer.set()


def test_deadline():
    answer = threading.Event()

    async def run():
        with pytest.raises(TimeoutError):
            await run_with_deadline("test-a", lambda: answer.wait(10), 0.05)
        with pytest.raises(TimeoutError):  # its thread is still busy
            await run_with_deadline("test-a", lambda: 1, 0.05)
        assert await run_with_deadline("test-b", lambda: 2, 5) == 2
        answer.set()
        assert await run_with_deadline("test-a", lambda: 3, 5) == 3

    asyncio.run(run())


# --- The task queue ---


def test_hung_queue():
    proxy = FreezableProxy(("127.0.0.1", 1))
    proxy.freeze()
    app = Celery(broker=f"redis://127.0.0.1:{proxy.port}/0")
    for name in ("broker_transport_options", "task_publish_retry_policy"):
        app.conf[name] = celery_app.conf[name]
    try:
        start = time.monotonic()
        with pytest.raises(BrokerError):
            app.send_task("anything", ignore_result=True)
        assert time.monotonic() - start < 10
    finally:
        proxy.close()


def test_queue_timeouts():
    options = celery_app.conf.broker_transport_options
    assert options["socket_timeout"] == options["socket_connect_timeout"] == 2
