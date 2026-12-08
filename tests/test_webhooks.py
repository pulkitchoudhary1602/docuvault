import json
import runpy
import socket
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from celery.exceptions import Retry, SoftTimeLimitExceeded
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from app.core.config import settings
from app.models import User, WebhookDelivery, WebhookEndpoint
from app.services.events import emit_event
from app.services.notifications import make_event
from app.services.webhooks import (
    InvalidWebhookUrlError,
    UnresolvableHostError,
    create_deliveries_for_event,
    generate_secret,
    sign,
    signature_header,
    validate_webhook_url,
    verify_signature,
)
from app.tasks import webhooks as tasks
from app.tasks.webhooks import deliver_webhook

PASSWORD = "correct-password"
PUBLIC_IP = "93.184.216.34"
URL = "https://hooks.example.com:8443/path?x=1"
ALL_EVENTS = ["document.processed", "document.shared", "document.share_revoked"]


def set_dns(monkeypatch, *addresses):
    """Make every hostname point to these addresses. With none, lookups fail."""

    def getaddrinfo(host, port, *args, **kwargs):
        if not addresses:
            raise socket.gaierror("not found")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, 0)) for a in addresses]

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)


@pytest.fixture
def public_dns(monkeypatch):
    set_dns(monkeypatch, PUBLIC_IP)


# --- Signatures ---

SECRET = "whsec_test"
BODY = b'{"hello":"world"}'


def test_known_signature():
    # printf '1700000000.{"hello":"world"}' | openssl dgst -sha256 -hmac whsec_test
    expected = "f592bbf3951cfc94e560eecfb5d9dd4da6b0fff2e626235f8ab4b54860925d0b"

    assert sign(SECRET, 1700000000, BODY) == expected
    assert signature_header(SECRET, 1700000000, BODY) == f"v1={expected}"


def test_secrets_are_random():
    assert generate_secret().startswith("whsec_")
    assert generate_secret() != generate_secret()


@pytest.fixture(params=["app", "receiver script"])
def verify(request):
    """The app's verify_signature, and the copy in the receiver script."""
    if request.param == "app":
        return verify_signature
    script = Path(__file__).parent.parent / "scripts" / "webhook_receiver.py"
    return runpy.run_path(str(script))["verify_signature"]


@pytest.mark.parametrize("age", [0, 290, -290])
def test_valid_signature(verify, age):
    timestamp = int(time.time()) - age
    header = signature_header(SECRET, timestamp, BODY)

    assert verify(SECRET, header, str(timestamp), BODY, 300)


@pytest.mark.parametrize("age", [310, -310])
def test_old_or_future_timestamp(verify, age):
    timestamp = int(time.time()) - age
    header = signature_header(SECRET, timestamp, BODY)

    assert not verify(SECRET, header, str(timestamp), BODY, 300)


def test_invalid_signatures(verify):
    now = int(time.time())
    header = signature_header(SECRET, now, BODY)

    assert not verify(SECRET, header, str(now), BODY + b" ", 300)
    assert not verify("whsec_wrong", header, str(now), BODY, 300)
    assert not verify(SECRET, header, str(now - 1), BODY, 300)
    assert not verify(SECRET, header, "not a number", BODY, 300)
    for bad_header in ("", "é", header.removeprefix("v1="), header.replace("v1", "v2")):
        assert not verify(SECRET, bad_header, str(now), BODY, 300)


# --- URL checks ---


@pytest.mark.parametrize(
    "host",
    [
        "127.0.0.1",
        "localhost",
        "0.0.0.0",
        "10.1.2.3",
        "172.16.0.1",
        "192.168.1.1",
        "100.64.0.1",
        "169.254.169.254",
        "224.0.0.1",
        "240.0.0.1",
        "[::]",
        "[::1]",
        "[fc00::1]",
        "[fd12::1]",
        "[fe80::1]",
        "[ff02::1]",
        "[::ffff:127.0.0.1]",
        "[::ffff:169.254.169.254]",
        "[64:ff9b::7f00:1]",
        "[2002:7f00:1::]",
    ],
)
def test_private_addresses_are_rejected(host):
    with pytest.raises(InvalidWebhookUrlError, match="private network"):
        validate_webhook_url(f"https://{host}/")


@pytest.mark.parametrize(
    "addresses", [["10.0.0.1"], [PUBLIC_IP, "10.0.0.1"], [PUBLIC_IP, "::1"]]
)
def test_hostname_of_private_address_is_rejected(monkeypatch, addresses):
    set_dns(monkeypatch, *addresses)

    with pytest.raises(InvalidWebhookUrlError, match="private network"):
        validate_webhook_url(URL)


@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("http://example.com/", "https://"),
        ("file:///etc/passwd", "https://"),
        ("gopher://example.com/", "https://"),
        ("example.com", "https://"),
        ("https://user:pass@example.com/", "username"),
        ("https://user@example.com/", "username"),
        ("https://", "hostname"),
        ("https:///path", "hostname"),
        ("https://example.com:port/", "invalid"),
        ("https://exa\x00mple.com/", "invalid"),
    ],
)
def test_invalid_urls(public_dns, url, message):
    with pytest.raises(InvalidWebhookUrlError, match=message):
        validate_webhook_url(url)


def test_unknown_hostname(monkeypatch):
    set_dns(monkeypatch)

    with pytest.raises(UnresolvableHostError):
        validate_webhook_url(URL)


def test_public_address_is_accepted(monkeypatch):
    set_dns(monkeypatch, "2606:2800:220:1::1", PUBLIC_IP)

    assert validate_webhook_url(URL) == [PUBLIC_IP, "2606:2800:220:1::1"]


def test_private_networks_can_be_allowed(monkeypatch):
    monkeypatch.setattr(settings, "WEBHOOK_ALLOW_PRIVATE_NETWORKS", True)

    assert validate_webhook_url("http://127.0.0.1:9100/") == ["127.0.0.1"]
    for url in ("file:///etc/passwd", "http://user:pass@127.0.0.1/"):
        with pytest.raises(InvalidWebhookUrlError):
            validate_webhook_url(url)


# --- Delivering ---


@pytest.fixture
def owner_id(db_sessionmaker):
    user_id = uuid.uuid4()
    with db_sessionmaker.begin() as db:
        db.add(User(id=user_id, email="owner@example.com", password_hash="x"))
    return user_id


@pytest.fixture
def add_endpoint(db_sessionmaker, owner_id):
    def add(owner_id=owner_id, events=ALL_EVENTS, url=URL, **values):
        endpoint_id = uuid.uuid4()
        with db_sessionmaker.begin() as db:
            db.add(
                WebhookEndpoint(
                    id=endpoint_id,
                    owner_id=owner_id,
                    url=url,
                    secret=SECRET,
                    events=events,
                    **values,
                )
            )
        return endpoint_id

    return add


EVENT = make_event("document.processed", {"filename": "é.txt"})


@pytest.fixture
def add_delivery(db_sessionmaker):
    def add(endpoint_id, **values):
        delivery_id = uuid.uuid4()
        with db_sessionmaker.begin() as db:
            db.add(
                WebhookDelivery(
                    id=delivery_id,
                    endpoint_id=endpoint_id,
                    event_id=uuid.UUID(EVENT["id"]),
                    event_type=EVENT["type"],
                    payload=EVENT,
                    **values,
                )
            )
        return delivery_id

    return add


@pytest.fixture
def load(db_sessionmaker):
    def get(model, row_id):
        with db_sessionmaker() as db:
            return db.get(model, row_id)

    return get


class FakeReceiver:
    """Stands in for the user's server. Set `answer` to a status or an exception."""

    def __init__(self):
        self.answer = 200
        self.requests = []

    def handle(self, request):
        self.requests.append(request)
        if isinstance(self.answer, Exception):
            raise self.answer
        return httpx.Response(
            self.answer,
            headers={"Location": "https://other.example.com/"},
            content=self.body(),
        )

    async def body(self):
        yield b"response body"


@pytest.fixture
def receiver(monkeypatch, db_sessionmaker, public_dns):
    receiver = FakeReceiver()
    real_client = httpx.AsyncClient

    def fake_client(**kwargs):
        return real_client(transport=httpx.MockTransport(receiver.handle), **kwargs)

    monkeypatch.setattr(tasks.httpx, "AsyncClient", fake_client)
    monkeypatch.setattr(tasks, "SessionLocal", db_sessionmaker)
    return receiver


@pytest.fixture
def deliver(monkeypatch, receiver):
    """Run the task. Returns the delay of the retry it scheduled, or None."""

    def run(delivery_id):
        delays = []

        def retry(exc=None, countdown=None):
            delays.append(countdown)
            raise Retry

        monkeypatch.setattr(deliver_webhook, "retry", retry)
        try:
            deliver_webhook(str(delivery_id))
        except Retry:
            return delays[0]
        return None

    return run


@pytest.fixture
def endpoint_id(add_endpoint):
    return add_endpoint()


@pytest.fixture
def delivery_id(add_delivery, endpoint_id):
    return add_delivery(endpoint_id)


@pytest.fixture
def make_due(db_sessionmaker):
    """Pretend that the waiting time before the next attempt is over."""

    def run(delivery_id):
        with db_sessionmaker.begin() as db:
            delivery = db.get(WebhookDelivery, delivery_id)
            delivery.next_attempt_at = datetime.now(timezone.utc) - timedelta(seconds=1)

    return run


def test_success(deliver, receiver, load, delivery_id):
    assert deliver(delivery_id) is None

    delivery = load(WebhookDelivery, delivery_id)
    assert delivery.status == "success"
    assert delivery.attempt_count == 1
    assert delivery.last_status_code == 200
    assert delivery.last_error is None
    assert delivery.next_attempt_at is None
    assert delivery.delivered_at is not None


def test_request(deliver, receiver, delivery_id):
    deliver(delivery_id)

    [request] = receiver.requests
    assert request.method == "POST"
    # It connects to the address that was checked, as the original host.
    assert str(request.url) == f"https://{PUBLIC_IP}:8443/path?x=1"
    assert request.headers["Host"] == "hooks.example.com:8443"
    assert request.extensions["sni_hostname"] == "hooks.example.com"
    assert json.loads(request.content) == EVENT
    assert request.headers["Content-Type"] == "application/json"
    assert request.headers["User-Agent"] == "DocuVault-Webhooks/1.0"
    assert request.headers["X-DocuVault-Event"] == "document.processed"
    assert request.headers["X-DocuVault-Delivery"] == str(delivery_id)
    assert verify_signature(
        SECRET,
        request.headers["X-DocuVault-Signature"],
        request.headers["X-DocuVault-Timestamp"],
        request.content,
        tolerance=5,
    )


@pytest.mark.parametrize("code", [201, 204])
def test_other_success_codes(deliver, receiver, load, delivery_id, code):
    receiver.answer = code

    deliver(delivery_id)

    assert load(WebhookDelivery, delivery_id).status == "success"


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        (500, 500),
        (503, 503),
        (408, 408),
        (429, 429),
        (httpx.ReadTimeout("too slow"), None),
        (httpx.ConnectError("x" * 1000), None),
        (RuntimeError("bug"), None),
    ],
)
def test_temporary_failure_is_retried(
    deliver, receiver, load, endpoint_id, delivery_id, answer, code
):
    receiver.answer = answer
    before = datetime.now(timezone.utc).replace(tzinfo=None)

    delay = deliver(delivery_id)

    assert 30 <= delay <= 36  # 30 seconds and up to 20% more
    delivery = load(WebhookDelivery, delivery_id)
    assert delivery.status == "pending"
    assert delivery.attempt_count == 1
    assert delivery.last_status_code == code
    assert 0 < len(delivery.last_error) <= 500
    assert "response body" not in delivery.last_error
    waiting = delivery.next_attempt_at.replace(tzinfo=None) - before
    assert 30 <= waiting.total_seconds() <= 40
    assert load(WebhookEndpoint, endpoint_id).consecutive_failures == 0


@pytest.mark.parametrize("code", [301, 302, 307, 400, 401, 404, 410])
def test_permanent_failure_is_not_retried(
    deliver, receiver, load, endpoint_id, delivery_id, code
):
    receiver.answer = code

    assert deliver(delivery_id) is None

    assert len(receiver.requests) == 1  # redirects aren't followed
    delivery = load(WebhookDelivery, delivery_id)
    assert delivery.status == "failed"
    assert delivery.last_status_code == code
    assert load(WebhookEndpoint, endpoint_id).consecutive_failures == 1


def test_all_attempts(deliver, receiver, load, make_due, endpoint_id, delivery_id):
    receiver.answer = 500

    for attempt, seconds in enumerate([30, 120, 600, 3600, 21600], start=1):
        assert seconds <= deliver(delivery_id) <= seconds * 1.2
        assert load(WebhookDelivery, delivery_id).attempt_count == attempt
        make_due(delivery_id)
    assert deliver(delivery_id) is None

    delivery = load(WebhookDelivery, delivery_id)
    assert (delivery.status, delivery.attempt_count) == ("failed", 6)
    assert delivery.next_attempt_at is None
    assert load(WebhookEndpoint, endpoint_id).consecutive_failures == 1
    assert len(receiver.requests) == 6


def test_last_delay_is_repeated(
    deliver, receiver, make_due, delivery_id, monkeypatch
):
    monkeypatch.setattr(settings, "WEBHOOK_RETRY_DELAYS_SECONDS", [10])
    receiver.answer = 500
    deliver(delivery_id)
    make_due(delivery_id)

    assert 10 <= deliver(delivery_id) <= 12


def test_duplicate_tasks_send_one_request(
    deliver, receiver, load, make_due, delivery_id
):
    receiver.answer = 500
    assert deliver(delivery_id) is not None
    assert deliver(delivery_id) is None  # too early
    assert len(receiver.requests) == 1

    make_due(delivery_id)
    receiver.answer = 200
    deliver(delivery_id)
    deliver(delivery_id)  # already successful

    assert len(receiver.requests) == 2
    assert load(WebhookDelivery, delivery_id).attempt_count == 2


def test_inactive_endpoint_is_skipped(
    deliver, receiver, load, add_endpoint, add_delivery
):
    delivery_id = add_delivery(add_endpoint(is_active=False))

    assert deliver(delivery_id) is None

    assert receiver.requests == []
    assert load(WebhookDelivery, delivery_id).status == "pending"


def test_deleted_endpoint_is_skipped(
    deliver, receiver, db_sessionmaker, endpoint_id, delivery_id
):
    with db_sessionmaker.begin() as db:
        db.delete(db.get(WebhookEndpoint, endpoint_id))

    assert deliver(delivery_id) is None
    assert receiver.requests == []


def test_endpoint_deleted_during_the_request(
    deliver, receiver, db_sessionmaker, endpoint_id, delivery_id
):
    original = receiver.handle

    def handle(request):
        with db_sessionmaker.begin() as db:
            db.delete(db.get(WebhookEndpoint, endpoint_id))
        return original(request)

    receiver.handle = handle

    assert deliver(delivery_id) is None


def test_url_is_checked_again(deliver, receiver, load, delivery_id, monkeypatch):
    set_dns(monkeypatch, "169.254.169.254")

    assert deliver(delivery_id) is None

    assert receiver.requests == []
    delivery = load(WebhookDelivery, delivery_id)
    assert delivery.status == "failed"
    assert "private network" in delivery.last_error


def test_dns_failure_is_retried(deliver, receiver, delivery_id, monkeypatch):
    set_dns(monkeypatch)

    assert deliver(delivery_id) is not None


def test_database_error_is_retried(deliver, receiver, delivery_id, monkeypatch):
    def failing_session():
        raise OperationalError("select", {}, Exception("database is down"))

    monkeypatch.setattr(tasks, "SessionLocal", failing_session)

    assert deliver(delivery_id) > tasks.CLAIM_SECONDS


def test_time_limit_is_retried(deliver, receiver, load, delivery_id):
    receiver.answer = SoftTimeLimitExceeded()

    assert 30 <= deliver(delivery_id) <= 36

    delivery = load(WebhookDelivery, delivery_id)
    assert (delivery.status, delivery.attempt_count) == ("pending", 1)
    assert delivery.last_error == "The attempt took too long"
    assert delivery.next_attempt_at is not None


def test_time_limit_outside_the_request_is_retried(
    deliver, receiver, delivery_id, monkeypatch
):
    def slow_claim(delivery_id, lease):
        raise SoftTimeLimitExceeded

    monkeypatch.setattr(tasks, "claim_delivery", slow_claim)

    assert deliver(delivery_id) > tasks.CLAIM_SECONDS


def test_endpoint_is_disabled_after_failures(
    deliver, receiver, load, endpoint_id, add_delivery
):
    receiver.answer = 400
    for _ in range(9):
        deliver(add_delivery(endpoint_id))
    assert load(WebhookEndpoint, endpoint_id).is_active

    deliver(add_delivery(endpoint_id))

    endpoint = load(WebhookEndpoint, endpoint_id)
    assert not endpoint.is_active
    assert endpoint.disabled_reason == "too many consecutive failures"
    assert endpoint.consecutive_failures == 10
    deliver(add_delivery(endpoint_id))
    assert len(receiver.requests) == 10


def test_success_resets_the_failure_count(
    deliver, receiver, load, add_endpoint, add_delivery
):
    endpoint_id = add_endpoint(consecutive_failures=9)

    deliver(add_delivery(endpoint_id))

    assert load(WebhookEndpoint, endpoint_id).consecutive_failures == 0


# --- From event to deliveries ---


def test_only_the_right_endpoints_get_deliveries(
    db_sessionmaker, owner_id, add_endpoint
):
    other_id = uuid.uuid4()
    with db_sessionmaker.begin() as db:
        db.add(User(id=other_id, email="other@example.com", password_hash="x"))
    wanted = {add_endpoint(), add_endpoint(events=["document.shared"])}
    add_endpoint(events=["document.processed"])
    add_endpoint(is_active=False)
    add_endpoint(owner_id=other_id)
    event = make_event("document.shared", {"filename": "a.txt"})

    with db_sessionmaker.begin() as db:
        ids = create_deliveries_for_event(db, owner_id, event)

    with db_sessionmaker() as db:
        deliveries = db.scalars(select(WebhookDelivery)).all()
    assert {d.id for d in deliveries} == set(ids)
    assert {d.endpoint_id for d in deliveries} == wanted
    for delivery in deliveries:
        assert delivery.status == "pending"
        assert delivery.event_id == uuid.UUID(event["id"])
        assert delivery.event_type == "document.shared"
        assert delivery.payload == event


def test_emit_event(
    db_sessionmaker, owner_id, endpoint_id, bus, queued_webhooks
):
    with db_sessionmaker() as db:
        emit_event(db, bus, owner_id, "document.shared", {"filename": "a.txt"})

    with db_sessionmaker() as db:
        [delivery] = db.scalars(select(WebhookDelivery))
    assert queued_webhooks == [str(delivery.id)]
    assert bus.published == [(owner_id, delivery.payload)]  # the same event
    assert delivery.endpoint_id == endpoint_id


def test_emit_event_when_broker_is_down(
    db_sessionmaker, owner_id, add_endpoint, bus, monkeypatch
):
    attempts = []

    def failing_delay(delivery_id):
        attempts.append(delivery_id)
        raise ConnectionError("Redis is down")

    monkeypatch.setattr(deliver_webhook, "delay", failing_delay)
    add_endpoint()
    add_endpoint()

    with db_sessionmaker() as db:
        emit_event(db, bus, owner_id, "document.shared", {})

    with db_sessionmaker() as db:
        statuses = [d.status for d in db.scalars(select(WebhookDelivery))]
    assert statuses == ["pending", "pending"]
    assert len(bus.published) == 1
    assert len(attempts) == 1  # doesn't wait for each one


def test_emit_event_when_bus_is_down(
    db_sessionmaker, owner_id, endpoint_id, bus, queued_webhooks, monkeypatch
):
    def failing_publish(user_id, message):
        raise ConnectionError("bus is down")

    monkeypatch.setattr(bus, "publish", failing_publish)

    with db_sessionmaker() as db:
        emit_event(db, bus, owner_id, "document.shared", {})

    assert len(queued_webhooks) == 1


# --- API ---


def auth_headers(client, email):
    client.post("/auth/register", json={"email": email, "password": PASSWORD})
    response = client.post("/auth/login", data={"username": email, "password": PASSWORD})
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


@pytest.fixture
def alice(client, public_dns):
    return auth_headers(client, "alice@example.com")


@pytest.fixture
def bob(client, public_dns):
    return auth_headers(client, "bob@example.com")


def create(client, headers, **body):
    return client.post("/webhooks", headers=headers, json={"url": URL, **body})


@pytest.fixture
def webhook(client, alice):
    """The URL of a webhook of Alice's."""
    return f"/webhooks/{create(client, alice).json()['id']}"


def test_create(client, alice):
    response = create(client, alice)

    assert response.status_code == 201
    body = response.json()
    assert body["secret"].startswith("whsec_")
    assert body["url"] == URL
    assert body["events"] == ALL_EVENTS
    assert body["is_active"] is True
    assert body["disabled_reason"] is None
    assert body["consecutive_failures"] == 0
    assert "owner_id" not in body


def test_create_with_chosen_events(client, alice):
    events = ["document.shared", "document.shared", "document.processed"]

    body = create(client, alice, events=events).json()

    assert body["events"] == ["document.shared", "document.processed"]


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"url": "http://example.com/"}, 400),
        ({"url": "https://user:pass@example.com/"}, 400),
        ({"url": ""}, 422),
        ({"url": "https://example.com/" + "x" * 2048}, 422),
        ({"events": []}, 422),
        ({"events": ["unknown"]}, 422),
        ({"events": ["webhook.test"]}, 422),
    ],
)
def test_invalid_values(client, alice, webhook, body, code):
    assert create(client, alice, **body).status_code == code
    assert client.patch(webhook, headers=alice, json=body).status_code == code


def test_private_url_is_rejected(client, alice, webhook, monkeypatch):
    set_dns(monkeypatch, "127.0.0.1")

    response = create(client, alice)
    assert response.status_code == 400
    assert "private network" in response.json()["detail"]
    update = client.patch(webhook, headers=alice, json={"url": URL})
    assert update.status_code == 400


def test_endpoint_limit(client, alice, bob):
    codes = [create(client, alice).status_code for _ in range(6)]

    assert codes == [201] * 5 + [409]
    assert create(client, bob).status_code == 201


def test_rate_limit(client, alice, monkeypatch):
    monkeypatch.setattr(settings, "WEBHOOK_RATE_LIMIT", 1)
    create(client, alice)

    assert create(client, alice).status_code == 429


def test_secret_is_only_shown_on_create_and_rotate(client, alice, webhook):
    old_secret = create(client, alice).json()["secret"]
    rotated = client.post(f"{webhook}/rotate-secret", headers=alice)
    assert rotated.status_code == 200
    new_secret = rotated.json()["secret"]
    assert new_secret.startswith("whsec_") and new_secret != old_secret
    delivery_id = client.post(f"{webhook}/test", headers=alice).json()["delivery_id"]

    for response in [
        client.get("/webhooks", headers=alice),
        client.get(webhook, headers=alice),
        client.patch(webhook, headers=alice, json={"is_active": True}),
        client.get(f"{webhook}/deliveries", headers=alice),
        client.get(f"{webhook}/deliveries/{delivery_id}", headers=alice),
        client.post(f"{webhook}/deliveries/{delivery_id}/redeliver", headers=alice),
    ]:
        assert response.status_code in (200, 202)
        assert "whsec_" not in response.text
        assert '"secret"' not in response.text


def test_list_only_has_own_webhooks(client, alice, bob, webhook):
    create(client, bob)

    body = client.get("/webhooks", headers=alice).json()

    assert [f"/webhooks/{item['id']}" for item in body] == [webhook]


def test_update(client, alice, webhook):
    new = {
        "url": "https://new.example.com/",
        "events": ["document.shared"],
        "is_active": False,
    }

    response = client.patch(webhook, headers=alice, json=new)

    assert response.status_code == 200
    assert response.json() == client.get(webhook, headers=alice).json()
    assert {key: response.json()[key] for key in new} == new


def test_update_keeps_other_values(client, alice, webhook):
    before = client.get(webhook, headers=alice).json()

    after = client.patch(webhook, headers=alice, json={}).json()

    assert after == before


def test_enabling_again_clears_failures(client, alice, webhook, db_sessionmaker):
    with db_sessionmaker.begin() as db:
        endpoint = db.scalar(select(WebhookEndpoint))
        endpoint.is_active = False
        endpoint.disabled_reason = "too many consecutive failures"
        endpoint.consecutive_failures = 10

    body = client.patch(webhook, headers=alice, json={"is_active": True}).json()

    assert body["is_active"] is True
    assert body["disabled_reason"] is None
    assert body["consecutive_failures"] == 0


def test_delete(client, alice, webhook, db_sessionmaker):
    client.post(f"{webhook}/test", headers=alice)

    assert client.delete(webhook, headers=alice).status_code == 204

    assert client.get(webhook, headers=alice).status_code == 404
    with db_sessionmaker() as db:
        assert db.scalars(select(WebhookDelivery)).all() == []


REQUESTS = [
    ("GET", ""),
    ("PATCH", ""),
    ("POST", "/rotate-secret"),
    ("POST", "/test"),
    ("GET", "/deliveries"),
    ("GET", "/deliveries/{delivery_id}"),
    ("POST", "/deliveries/{delivery_id}/redeliver"),
    ("DELETE", ""),
]


@pytest.mark.parametrize(("method", "path"), REQUESTS)
def test_other_users_get_404(client, alice, bob, webhook, method, path):
    delivery_id = client.post(f"{webhook}/test", headers=alice).json()["delivery_id"]
    url = webhook + path.format(delivery_id=delivery_id)

    def send(headers):
        return client.request(
            method, url, headers=headers, json={} if method == "PATCH" else None
        )

    assert send({}).status_code == 401
    assert send(bob).status_code == 404
    assert send(alice).status_code in (200, 202, 204)


def test_delivery_of_another_webhook_is_not_found(client, alice, webhook):
    other = f"/webhooks/{create(client, alice).json()['id']}"
    delivery_id = client.post(f"{other}/test", headers=alice).json()["delivery_id"]

    response = client.get(f"{webhook}/deliveries/{delivery_id}", headers=alice)

    assert response.status_code == 404


def test_test_event(client, alice, webhook, queued_webhooks):
    response = client.post(f"{webhook}/test", headers=alice)

    assert response.status_code == 202
    delivery_id = response.json()["delivery_id"]
    assert queued_webhooks == [delivery_id]
    body = client.get(f"{webhook}/deliveries/{delivery_id}", headers=alice).json()
    assert body["event_type"] == "webhook.test"
    assert body["status"] == "pending"
    assert set(body["payload"]) == {"id", "type", "timestamp", "data"}
    assert body["payload"]["id"] == body["event_id"]
    assert body["payload"]["type"] == "webhook.test"


def test_list_deliveries(client, alice, webhook, db_sessionmaker):
    ids = [
        client.post(f"{webhook}/test", headers=alice).json()["delivery_id"]
        for _ in range(3)
    ]
    with db_sessionmaker.begin() as db:
        # SQLite timestamps only have whole seconds, so set distinct ones.
        for day, delivery_id in enumerate(ids, start=1):
            delivery = db.get(WebhookDelivery, uuid.UUID(delivery_id))
            delivery.created_at = datetime(2026, 1, day, tzinfo=timezone.utc)
            delivery.status = "failed" if day == 1 else "success"

    def get(**params):
        response = client.get(f"{webhook}/deliveries", headers=alice, params=params)
        assert response.status_code == 200
        assert "payload" not in response.text
        body = response.json()
        return [item["id"] for item in body["items"]], body["total"]

    assert get() == ([ids[2], ids[1], ids[0]], 3)
    assert get(limit=1, offset=1) == ([ids[1]], 3)
    assert get(status="failed") == ([ids[0]], 1)
    assert get(status="pending") == ([], 0)
    response = client.get(f"{webhook}/deliveries?status=unknown", headers=alice)
    assert response.status_code == 422


@pytest.mark.parametrize("answer", [200, 400])
def test_redeliver(client, alice, webhook, queued_webhooks, deliver, receiver, answer):
    receiver.answer = answer
    delivery_id = client.post(f"{webhook}/test", headers=alice).json()["delivery_id"]
    deliver(delivery_id)
    url = f"{webhook}/deliveries/{delivery_id}"
    assert client.get(url, headers=alice).json()["status"] != "pending"

    response = client.post(f"{url}/redeliver", headers=alice)

    assert response.status_code == 202
    body = response.json()
    assert (body["status"], body["attempt_count"]) == ("pending", 0)
    assert (body["last_error"], body["delivered_at"]) == (None, None)
    assert queued_webhooks == [delivery_id, delivery_id]
    receiver.answer = 200
    deliver(delivery_id)
    assert client.get(url, headers=alice).json()["status"] == "success"
    assert len(receiver.requests) == 2


def test_inactive_webhook_cannot_send(client, alice, webhook, queued_webhooks):
    delivery_id = client.post(f"{webhook}/test", headers=alice).json()["delivery_id"]
    client.patch(webhook, headers=alice, json={"is_active": False})

    for path in ("/test", f"/deliveries/{delivery_id}/redeliver"):
        assert client.post(webhook + path, headers=alice).status_code == 409
    assert len(queued_webhooks) == 1


def test_sharing_creates_deliveries(client, alice, bob, db_sessionmaker):
    bobs_id = create(client, bob).json()["id"]
    create(client, alice)  # Alice isn't notified of her own actions
    document = client.post(
        "/documents",
        headers=alice,
        files={"file": ("notes.txt", b"hello", "text/plain")},
    ).json()
    shares = f"/documents/{document['id']}/shares"

    response = client.post(
        shares, headers=alice, json={"email": "bob@example.com", "permission": "view"}
    )
    assert response.status_code == 201
    bobs_user_id = response.json()["user_id"]
    response = client.delete(f"{shares}/{bobs_user_id}", headers=alice)
    assert response.status_code == 204

    with db_sessionmaker() as db:
        deliveries = db.scalars(select(WebhookDelivery)).all()
    assert {d.endpoint_id for d in deliveries} == {uuid.UUID(bobs_id)}
    assert {d.event_type for d in deliveries} == {
        "document.shared", "document.share_revoked",
    }


# --- Limits ---


def test_sending_is_rate_limited(client, alice, bob, monkeypatch):
    monkeypatch.setattr(settings, "WEBHOOK_SEND_RATE_LIMIT", 2)
    url = f"/webhooks/{create(client, alice).json()['id']}"

    response = client.post(f"{url}/test", headers=alice)
    assert response.status_code == 202
    redeliver = f"{url}/deliveries/{response.json()['delivery_id']}/redeliver"
    assert client.post(redeliver, headers=alice).status_code == 202
    for path in (redeliver, f"{url}/test"):
        response = client.post(path, headers=alice)
        assert response.status_code == 429
        assert int(response.headers["Retry-After"]) > 0
    assert client.post(f"{url}/test", headers=bob).status_code == 404


def test_delivery_list_offset(client, alice):
    url = f"/webhooks/{create(client, alice).json()['id']}/deliveries"

    assert client.get(f"{url}?offset=100000", headers=alice).status_code == 200
    for offset in (100001, 10**30):
        assert client.get(f"{url}?offset={offset}", headers=alice).status_code == 422
