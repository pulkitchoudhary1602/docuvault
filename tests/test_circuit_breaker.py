import asyncio
import logging
import threading
import time
import uuid

import pytest
from fastapi.testclient import TestClient
from redis.asyncio.connection import Connection as AsyncConnection
from redis.exceptions import ResponseError
from starlette.websockets import WebSocketDisconnect

from app.api import health
from app.api import search as search_api
from app.core import rate_limit
from app.core.circuit_breaker import CircuitBreaker, CircuitOpenError
from app.core.config import settings
from app.core.redis import get_redis
from app.core.security import create_access_token
from app.main import app
from app.services import notifications
from app.services.notifications import RedisEventBus, get_event_bus, publish_event

PASSWORD = "correct-password"
OPEN_SECONDS = 30


# --- The circuit breaker by itself ---


class Service:
    """Something to call through the breaker. Set error to make it fail."""

    def __init__(self):
        self.error = None
        self.calls = 0

    def __call__(self):
        self.calls += 1
        if self.error:
            raise self.error
        return "result"


@pytest.fixture
def service():
    return Service()


@pytest.fixture
def small(breaker):
    """A breaker that opens after 3 failures."""
    return CircuitBreaker(
        "test",
        failure_threshold=3,
        open_seconds=OPEN_SECONDS,
        failure_types=(OSError,),
        clock=breaker.clock,
    )


def fail(breaker, service, times=1, error=OSError):
    service.error = error()
    for _ in range(times):
        with pytest.raises(error):
            breaker.call(service)
    service.error = None


def assert_rejects(breaker, service):
    before = service.calls
    with pytest.raises(CircuitOpenError):
        breaker.call(service)
    assert service.calls == before


def test_opens_exactly_at_the_threshold(small, service):
    fail(small, service, times=2)
    assert small.state == "closed"
    fail(small, service)
    assert small.state == "open"


def test_success_resets_the_count(small, service):
    fail(small, service, times=2)
    assert small.call(service) == "result"
    fail(small, service, times=2)
    assert small.state == "closed"


def test_open_rejects_without_calling(small, service):
    fail(small, service, times=3)
    small.clock.now += OPEN_SECONDS - 0.1

    assert_rejects(small, service)
    assert small.state == "open"
    assert (small.calls, small.failures, small.short_circuited) == (4, 3, 1)


def test_successful_trial_closes(small, service):
    fail(small, service, times=3)
    small.clock.now += OPEN_SECONDS

    assert small.call(service) == "result"

    assert small.state == "closed"
    fail(small, service, times=2)  # the count starts again at 0
    assert small.state == "closed"


def test_failed_trial_reopens_for_the_full_duration(small, service):
    fail(small, service, times=3)
    small.clock.now += OPEN_SECONDS + 5

    fail(small, service)

    assert small.state == "open"
    small.clock.now += OPEN_SECONDS - 0.1
    assert_rejects(small, service)
    small.clock.now += 0.1
    assert small.call(service) == "result"


def test_half_open_allows_one_call_at_a_time(small, service):
    fail(small, service, times=3)
    small.clock.now += OPEN_SECONDS
    started, finish = threading.Event(), threading.Event()

    def slow():
        started.set()
        assert finish.wait(5)

    thread = threading.Thread(target=small.call, args=(slow,))
    thread.start()
    assert started.wait(5)
    assert small.state == "half_open"
    assert_rejects(small, service)
    assert_rejects(small, service)
    finish.set()
    thread.join()

    assert small.state == "closed"


def test_only_one_of_many_threads_gets_the_trial(small, service):
    fail(small, service, times=3)
    small.clock.now += OPEN_SECONDS
    barrier, finish, trials, rejected = threading.Barrier(8), threading.Event(), [], []

    def trial():
        trials.append(1)
        assert finish.wait(5)

    def run():
        barrier.wait(5)
        try:
            small.call(trial)
        except CircuitOpenError:
            rejected.append(1)
            if len(rejected) == 7:
                finish.set()

    threads = [threading.Thread(target=run) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert (len(trials), len(rejected)) == (1, 7)


def test_other_errors_do_not_count(small, service):
    fail(small, service, times=5, error=ValueError)
    assert (small.state, small.failures) == ("closed", 0)


def test_other_errors_free_the_trial(small, service):
    fail(small, service, times=3)
    small.clock.now += OPEN_SECONDS
    fail(small, service, error=ValueError)

    assert small.state == "half_open"
    assert small.call(service) == "result"


@pytest.mark.parametrize("error", [None, OSError])
def test_call_from_before_opening_changes_nothing(small, service, error):
    """It started while closed, and ends while a trial is running."""
    old = small.attempt()
    old.__enter__()
    fail(small, service, times=3)
    small.clock.now += OPEN_SECONDS
    with small.attempt():
        old.__exit__(error, error and error(), None)

        assert small.state == "half_open"
        assert_rejects(small, service)
    assert small.state == "closed"


def test_transitions_are_logged_once(small, service, caplog):
    caplog.set_level(logging.DEBUG, logger="app.core.circuit_breaker")
    fail(small, service, times=3)
    for _ in range(10):
        assert_rejects(small, service)
    small.clock.now += OPEN_SECONDS
    small.call(service)
    small.call(service)

    assert [record.getMessage() for record in caplog.records] == [
        "Circuit test: closed -> open (failures in a row: 3)",
        "Circuit test: open -> half_open (failures in a row: 3)",
        "Circuit test: half_open -> closed (failures in a row: 0)",
    ]


# --- In the app ---


@pytest.fixture
def network(redis_client, monkeypatch):
    """Collects the attempts to use a connection to Redis."""
    original, calls = redis_client.connection_pool.get_connection, []

    def get_connection(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(redis_client.connection_pool, "get_connection", get_connection)
    return calls


@pytest.fixture
def alice(client):
    body = {"email": "alice@example.com", "password": PASSWORD}
    user = client.post("/auth/register", json=body).json()
    token = create_access_token(uuid.UUID(user["id"]))
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture(autouse=True)
def fake_search(monkeypatch):
    monkeypatch.setattr(search_api, "search_documents", lambda *args, **kwargs: ([], 7))


@pytest.fixture
def redis_bus(redis_client, monkeypatch):
    monkeypatch.setattr(notifications, "get_redis", lambda: redis_client)
    return RedisEventBus()


def search(client, headers):
    response = client.get("/search", headers=headers, params={"q": "apple"})
    assert response.status_code == 200
    assert response.json()["total"] == 7
    return response.headers["X-Cache"]


def open_circuit(breaker):
    while breaker.state != "open":
        with pytest.raises(OSError), breaker.attempt():
            raise OSError


def test_real_client_uses_the_breaker_and_timeouts(breaker):
    get_redis.cache_clear()
    client = get_redis()
    options = client.connection_pool.connection_kwargs
    assert options["socket_timeout"] == settings.REDIS_SOCKET_TIMEOUT_SECONDS
    assert options["socket_connect_timeout"] == settings.REDIS_SOCKET_TIMEOUT_SECONDS
    open_circuit(breaker)

    with pytest.raises(CircuitOpenError):
        client.get("x")
    with client.pipeline() as pipeline, pytest.raises(CircuitOpenError):
        pipeline.incr("x").execute()
    get_redis.cache_clear()


def test_redis_is_not_called_after_the_threshold(
    client, alice, redis_server, redis_bus, breaker, network
):
    redis_server.connected = False
    for _ in range(breaker.failure_threshold):
        publish_event(redis_bus, uuid.uuid4(), "test", {})
    assert breaker.state == "open"
    assert len(network) > 0
    before = len(network)

    start = time.perf_counter()
    for _ in range(10):
        assert search(client, alice) == "BYPASS"
        publish_event(redis_bus, uuid.uuid4(), "test", {})

    assert len(network) == before
    assert time.perf_counter() - start < 2


def test_searching_opens_the_circuit(client, alice, redis_server, breaker, network):
    """The rate limiter (a pipeline) and the cache count together."""
    redis_server.connected = False
    network.clear()

    for _ in range(6):
        assert search(client, alice) == "BYPASS"

    assert breaker.state == "open"
    assert len(network) == breaker.failure_threshold


def test_recovery(client, alice, redis_server, breaker):
    redis_server.connected = False
    for _ in range(3):
        search(client, alice)
    redis_server.connected = True
    assert search(client, alice) == "BYPASS"  # still open

    breaker.clock.now += OPEN_SECONDS

    assert search(client, alice) == "MISS"
    assert search(client, alice) == "HIT"
    assert breaker.state == "closed"


def test_errors_sent_by_redis_do_not_open_the_circuit(redis_client, breaker):
    redis_client.set("text", "x")
    for _ in range(10):
        with pytest.raises(ResponseError):
            redis_client.incr("text")
    assert breaker.state == "closed"


def test_no_log_spam_while_open(client, alice, redis_bus, breaker, caplog):
    open_circuit(breaker)
    caplog.clear()

    search(client, alice)
    publish_event(redis_bus, uuid.uuid4(), "test", {})

    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []


# --- Readiness ---


@pytest.fixture
def redis_check(client, monkeypatch):
    monkeypatch.setattr(health, "ping_postgres", lambda: None)

    def get():
        response = client.get("/health/ready")
        assert response.status_code == 200
        body = response.json()
        check = body["checks"]["redis"]
        assert "circuit" not in body["checks"]["postgres"]
        return body["status"], check["status"], check["circuit"]

    return get


def test_readiness(redis_check, redis_server, breaker, network):
    assert redis_check() == ("ok", "up", "closed")
    redis_server.connected = False
    assert redis_check() == ("degraded", "down", "closed")
    open_circuit(breaker)
    network.clear()
    redis_server.connected = True

    assert redis_check() == ("degraded", "down", "open")
    assert network == []

    breaker.clock.now += OPEN_SECONDS
    assert redis_check() == ("ok", "up", "closed")


def test_readiness_during_a_trial(redis_check, breaker, network):
    open_circuit(breaker)
    breaker.clock.now += OPEN_SECONDS

    with breaker.attempt():
        assert redis_check() == ("degraded", "down", "half_open")
    assert network == []


# --- WebSocket ---


@pytest.fixture
def async_connects(monkeypatch):
    """Collects the WebSocket endpoint's attempts to connect to Redis, which all fail."""
    attempts = []

    async def connect(self, *args, **kwargs):
        attempts.append(1)
        raise ConnectionError("Redis is down")

    for name in ("connect", "connect_check_health"):
        monkeypatch.setattr(AsyncConnection, name, connect)
    return attempts


def websocket_close_code(client, headers):
    token = headers["Authorization"].removeprefix("Bearer ")
    with client.websocket_connect("/ws/notifications") as websocket:
        websocket.send_json({"type": "auth", "token": token})
        with pytest.raises(WebSocketDisconnect) as error:
            websocket.receive_json()
    return error.value.code


def test_websocket_while_open(client, alice, redis_bus, breaker, async_connects):
    app.dependency_overrides[get_event_bus] = lambda: redis_bus
    open_circuit(breaker)

    assert websocket_close_code(client, alice) == 1013

    assert async_connects == []


def test_failing_websockets_open_the_circuit(
    client, alice, redis_bus, breaker, async_connects
):
    app.dependency_overrides[get_event_bus] = lambda: redis_bus

    codes = [websocket_close_code(client, alice) for _ in range(6)]

    assert codes == [1011] * 5 + [1013]
    assert breaker.state == "open"


def test_cancelled_attempt_frees_the_trial(breaker):
    """Like a browser that leaves while the WebSocket is subscribing."""
    open_circuit(breaker)
    breaker.clock.now += OPEN_SECONDS

    async def subscribe():
        with breaker.attempt():
            await asyncio.sleep(60)

    async def main():
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(subscribe(), 0.01)

    asyncio.run(main())
    with breaker.attempt():
        pass
    assert breaker.state == "closed"


# --- Rate limits without Redis ---


@pytest.fixture
def limiter_time(monkeypatch):
    state = {"now": 6000.0}
    monkeypatch.setattr(rate_limit, "current_time", lambda: state["now"])
    return state


def login(client):
    return client.post("/auth/login", data={"username": "x@example.com", "password": "x"})


@pytest.mark.parametrize("circuit", ["open", "closed"])
def test_login_is_limited_without_redis(
    client, redis_server, breaker, limiter_time, monkeypatch, circuit
):
    monkeypatch.setattr(settings, "AUTH_RATE_LIMIT", 3)
    redis_server.connected = False
    if circuit == "open":
        open_circuit(breaker)

    responses = [login(client) for _ in range(4)]

    assert [r.status_code for r in responses] == [401, 401, 401, 429]
    assert responses[0].headers["X-RateLimit-Remaining"] == "2"
    assert responses[3].headers["Retry-After"] == "60"
    assert login(TestClient(app, client=("10.0.0.2", 1))).status_code == 401
    limiter_time["now"] += 60
    assert login(client).status_code == 401


def test_register_is_limited_without_redis(
    client, redis_server, limiter_time, monkeypatch
):
    monkeypatch.setattr(settings, "AUTH_RATE_LIMIT", 1)
    redis_server.connected = False
    body = {"email": "a@example.com", "password": PASSWORD}

    assert client.post("/auth/register", json=body).status_code == 201
    assert client.post("/auth/register", json=body).status_code == 429
    assert login(client).status_code == 401  # counted separately


def test_local_counter_is_not_used_with_redis(client, local_counter):
    login(client)
    assert local_counter.counts == {}


def test_other_endpoints_are_not_limited_without_redis(
    client, alice, redis_server, local_counter, monkeypatch
):
    monkeypatch.setattr(settings, "SEARCH_RATE_LIMIT", 1)
    redis_server.connected = False

    assert [search(client, alice) for _ in range(3)] == ["BYPASS"] * 3
    assert local_counter.counts == {}


def test_local_counter_evicts_old_windows(local_counter):
    for n in range(50):
        local_counter.count_request(f"login:{n}", 60)
    assert len(local_counter.counts) == 50

    assert local_counter.count_request("login:0", 120) == 1

    assert local_counter.counts == {"login:0": 1}


def test_local_counter_is_bounded_within_a_window(local_counter, monkeypatch):
    monkeypatch.setattr(local_counter, "MAX_KEYS", 3)
    for n in range(10):
        local_counter.count_request(f"login:{n}", 60)

    assert list(local_counter.counts) == ["login:7", "login:8", "login:9"]
    assert local_counter.count_request("login:8", 60) == 2
