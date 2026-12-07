import json
import uuid
from contextlib import ExitStack, asynccontextmanager
from datetime import datetime, timedelta

import pytest
from starlette.websockets import WebSocketDisconnect

from app.api import ws as ws_api
from app.core.config import settings
from app.core.security import create_access_token
from app.models import User
from app.services import notifications
from app.services.connections import manager
from app.services.notifications import RedisEventBus, publish_event

PASSWORD = "correct-password"
URL = "/ws/notifications"


@pytest.fixture
def client(client):
    with client:  # runs all connections in one event loop, like a real server
        yield client


class LoggedInUser:
    def __init__(self, client, email):
        self.id = uuid.UUID(
            client.post(
                "/auth/register", json={"email": email, "password": PASSWORD}
            ).json()["id"]
        )
        self.token = client.post(
            "/auth/login", data={"username": email, "password": PASSWORD}
        ).json()["access_token"]
        self.headers = {"Authorization": f"Bearer {self.token}"}


@pytest.fixture
def alice(client):
    return LoggedInUser(client, "alice@example.com")


@pytest.fixture
def bob(client):
    return LoggedInUser(client, "bob@example.com")


@pytest.fixture
def connect(client):
    """Open a WebSocket and log in. All are closed at the end of the test."""
    with ExitStack() as stack:

        def run(user):
            websocket = stack.enter_context(client.websocket_connect(URL))
            websocket.send_json({"type": "auth", "token": user.token})
            assert websocket.receive_json() == {
                "type": "ready", "user_id": str(user.id),
            }
            return websocket

        yield run


def assert_closed(websocket, code):
    with pytest.raises(WebSocketDisconnect) as error:
        websocket.receive_json()
    assert error.value.code == code
    return error.value


# --- Handshake ---


def test_valid_token(connect, alice):
    connect(alice)

    assert manager.count(alice.id) == 1


def auth(token):
    return json.dumps({"type": "auth", "token": token})


@pytest.mark.parametrize(
    "message",
    [
        auth("garbage"),
        auth("\ud800"),
        auth(None),
        auth(123),
        '{"type": "auth"}',
        '{"type": "ping"}',
        "[]",
        "not json",
        "",
        b"\x00binary",
    ],
)
def test_bad_first_message(client, message):
    with client.websocket_connect(URL) as websocket:
        if isinstance(message, bytes):
            websocket.send_bytes(message)
        else:
            websocket.send_text(message)

        assert assert_closed(websocket, 4401).reason == "Authentication failed"


def test_valid_token_without_auth_type(client, alice):
    with client.websocket_connect(URL) as websocket:
        websocket.send_json({"type": "hello", "token": alice.token})

        assert_closed(websocket, 4401)


def test_expired_token(client, alice, monkeypatch):
    monkeypatch.setattr(settings, "ACCESS_TOKEN_EXPIRE_MINUTES", -1)
    with client.websocket_connect(URL) as websocket:
        websocket.send_text(auth(create_access_token(alice.id)))

        assert_closed(websocket, 4401)


def test_deleted_user(client, alice, db_sessionmaker):
    with db_sessionmaker.begin() as db:
        db.delete(db.get(User, alice.id))
    with client.websocket_connect(URL) as websocket:
        websocket.send_text(auth(alice.token))

        assert_closed(websocket, 4401)


def test_no_message_in_time(client, monkeypatch):
    monkeypatch.setattr(ws_api, "AUTH_TIMEOUT_SECONDS", 0.05)
    with client.websocket_connect(URL) as websocket:
        assert_closed(websocket, 4401)


def test_client_leaves_before_logging_in(client):
    with client.websocket_connect(URL):
        pass


# --- After the handshake ---


def test_ping(connect, alice):
    websocket = connect(alice)

    websocket.send_json({"type": "something else"})  # ignored
    websocket.send_json({"type": "ping"})

    assert websocket.receive_json() == {"type": "pong"}


@pytest.mark.parametrize("message", ["not json", "[]"])
def test_invalid_message(connect, alice, message):
    websocket = connect(alice)

    websocket.send_text(message)

    assert_closed(websocket, 4400)


def test_event_envelope(connect, alice, bus):
    websocket = connect(alice)

    publish_event(bus, alice.id, "test", {"number": 1})

    event = websocket.receive_json()
    assert set(event) == {"id", "type", "timestamp", "data"}
    assert str(uuid.UUID(event["id"])) == event["id"]
    assert event["type"] == "test"
    assert datetime.fromisoformat(event["timestamp"]).utcoffset() == timedelta(0)
    assert event["data"] == {"number": 1}


def test_events_only_reach_their_user(connect, alice, bob, bus):
    alices, bobs = connect(alice), connect(bob)

    publish_event(bus, alice.id, "for alice", {})
    publish_event(bus, bob.id, "for bob", {})

    # Bob's first event is his own, so he didn't get Alice's.
    assert alices.receive_json()["type"] == "for alice"
    assert bobs.receive_json()["type"] == "for bob"


def test_all_connections_of_a_user_get_events(connect, alice, bus):
    websockets = [connect(alice) for _ in range(3)]

    publish_event(bus, alice.id, "test", {})

    events = [websocket.receive_json() for websocket in websockets]
    assert events[0]["type"] == "test"
    assert events[0] == events[1] == events[2]


def test_bus_failing_while_connected(connect, alice, bus, monkeypatch):
    @asynccontextmanager
    async def failing_subscribe(user_id):
        async def messages():
            raise ConnectionError("Redis went away")
            yield

        yield messages()

    monkeypatch.setattr(bus, "subscribe", failing_subscribe)

    assert_closed(connect(alice), 1011)


def test_bus_down_when_connecting(client, alice, bus, monkeypatch):
    @asynccontextmanager
    async def failing_subscribe(user_id):
        raise ConnectionError("Redis is down")
        yield

    monkeypatch.setattr(bus, "subscribe", failing_subscribe)
    with client.websocket_connect(URL) as websocket:
        websocket.send_text(auth(alice.token))

        assert_closed(websocket, 1011)
    assert manager.count(alice.id) == 0


# --- Connection manager ---


def test_connection_limit(client, connect, alice, bob, bus):
    websockets = [connect(alice) for _ in range(5)]

    with client.websocket_connect(URL) as sixth:
        sixth.send_text(auth(alice.token))
        assert_closed(sixth, 4429)

    assert manager.count(alice.id) == 5
    publish_event(bus, alice.id, "test", {})  # the others still work
    assert websockets[0].receive_json()["type"] == "test"
    connect(bob)  # and so do other users


def test_closed_connections_make_room(client, alice):
    for _ in range(6):
        with client.websocket_connect(URL) as websocket:
            websocket.send_text(auth(alice.token))
            assert websocket.receive_json()["type"] == "ready"
            assert manager.count(alice.id) == 1
        assert manager.count(alice.id) == 0


def test_close_all(client, connect, alice, bob):
    websockets = [connect(alice), connect(alice), connect(bob)]

    client.portal.call(manager.close_all)

    for websocket in websockets:
        assert_closed(websocket, 1001)


# --- Where events come from (test_tasks.py has document.processed) ---


@pytest.fixture
def document(client, alice):
    return client.post(
        "/documents",
        headers=alice.headers,
        files={"file": ("notes.txt", b"hello", "text/plain")},
    ).json()


def share(client, alice, document, permission="view"):
    return client.post(
        f"/documents/{document['id']}/shares",
        headers=alice.headers,
        json={"email": "bob@example.com", "permission": permission},
    )


def remove_share(client, remover, document, grantee):
    return client.delete(
        f"/documents/{document['id']}/shares/{grantee.id}", headers=remover.headers
    )


def test_sharing_notifies_the_grantee(client, connect, alice, bob, document, bus):
    websocket = connect(bob)

    for permission in ("view", "edit"):
        share(client, alice, document, permission)

        event = websocket.receive_json()
        assert event["type"] == "document.shared"
        assert event["data"] == {
            "document_id": document["id"],
            "filename": "notes.txt",
            "permission": permission,
            "shared_by": "alice@example.com",
        }
    assert [user_id for user_id, _ in bus.published] == [bob.id, bob.id]


def test_revoking_notifies_the_grantee(client, connect, alice, bob, document):
    share(client, alice, document)
    websocket = connect(bob)

    remove_share(client, alice, document, bob)

    event = websocket.receive_json()
    assert event["type"] == "document.share_revoked"
    assert event["data"] == {"document_id": document["id"], "filename": "notes.txt"}


def test_removing_your_own_share_notifies_nobody(client, alice, bob, document, bus):
    share(client, alice, document)
    bus.published.clear()

    assert remove_share(client, bob, document, bob).status_code == 204
    assert bus.published == []


def test_failed_sharing_notifies_nobody(client, bob, document, bus):
    assert share(client, bob, document).status_code == 404
    assert bus.published == []


# --- Event bus is down ---


def test_publish_event_does_not_raise(redis_client, redis_server, monkeypatch):
    monkeypatch.setattr(notifications, "get_redis", lambda: redis_client)
    redis_server.connected = False

    publish_event(RedisEventBus(), uuid.uuid4(), "test", {})


def test_redis_bus_publishes_to_the_users_channel(redis_client, monkeypatch):
    monkeypatch.setattr(notifications, "get_redis", lambda: redis_client)
    user_id = uuid.uuid4()
    pubsub = redis_client.pubsub(ignore_subscribe_messages=True)
    pubsub.subscribe(f"notifications:{user_id}")
    pubsub.get_message()  # skip the confirmation

    publish_event(RedisEventBus(), user_id, "test", {})

    assert json.loads(pubsub.get_message()["data"])["type"] == "test"


def test_sharing_works_when_bus_is_down(
    client, alice, bob, document, bus, monkeypatch
):
    def failing_publish(user_id, message):
        raise ConnectionError("bus is down")

    monkeypatch.setattr(bus, "publish", failing_publish)

    assert share(client, alice, document).status_code == 201
    assert remove_share(client, alice, document, bob).status_code == 204


# --- Demo page ---


def test_demo_page(client):
    response = client.get("/demo")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert URL in response.text
    assert "innerHTML" not in response.text
    assert "localStorage" not in response.text
