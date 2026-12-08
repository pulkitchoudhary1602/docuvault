import json
import logging
import os
import re
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from celery.exceptions import Retry
from celery.signals import worker_init, worker_ready
from prometheus_client import CONTENT_TYPE_LATEST, Gauge
from prometheus_client.parser import text_string_to_metric_families
from pydantic import ValidationError
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy.exc import OperationalError

from app.api import search as search_api
from app.core import metrics
from app.core.config import (
    InsecureSettingsError,
    Settings,
    settings,
    validate_production_settings,
)
from app.models import User, WebhookDelivery, WebhookEndpoint
from app.services import ocr, state_metrics
from app.services.extraction import PDF, TXT
from app.tasks import celery_app as celery_module
from app.tasks import documents, sweepers, webhooks
from app.tasks.documents import process_document
from tests.test_extraction import make_pdf
from tests.test_ocr import LONG_TEXT, make_scan

PASSWORD = "correct-password"
OBSERVABILITY = Path(__file__).parent.parent / "observability"


class Scraped:
    """The parsed /metrics."""

    def __init__(self, text):
        self.text = text
        self.samples = [
            sample
            for family in text_string_to_metric_families(text)
            for sample in family.samples
        ]

    def __call__(self, name, **labels):
        """The sum of the values that have these labels. None if there are none."""
        values = [
            sample.value
            for sample in self.samples
            if sample.name == name and labels.items() <= sample.labels.items()
        ]
        return sum(values) if values else None

    def labels(self, name, label):
        return {s.labels[label] for s in self.samples if s.name == name}


@pytest.fixture
def scrape(client):
    def run():
        response = client.get("/metrics")
        assert response.status_code == 200, response.text
        return Scraped(response.text)

    return run


@pytest.fixture
def alice(client):
    body = {"email": "alice@example.com", "password": PASSWORD}
    client.post("/auth/register", json=body)
    login = client.post(
        "/auth/login", data={"username": body["email"], "password": PASSWORD}
    )
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


def upload(client, headers, data=b"hello", content_type=TXT, name="notes.txt"):
    response = client.post(
        "/documents", headers=headers, files={"file": (name, data, content_type)}
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


# --- The endpoint ---


def test_format(client):
    client.get("/health")

    response = client.get("/metrics")

    assert response.headers["Content-Type"] == CONTENT_TYPE_LATEST
    assert response.headers["Content-Type"].startswith("text/plain")
    assert "# TYPE http_requests_total counter" in response.text
    assert "# TYPE http_request_duration_seconds histogram" in response.text
    scraped = Scraped(response.text)
    names = [(s.name, tuple(sorted(s.labels.items()))) for s in scraped.samples]
    assert len(names) == len(set(names))
    assert "_created" not in response.text


def test_no_token_needed_by_default(client):
    assert client.get("/metrics").status_code == 200


@pytest.mark.parametrize(
    ("header", "code"),
    [
        (None, 401),
        ("Bearer wrong", 401),
        ("Bearer", 401),
        ("Bearer ", 401),
        ("Basic s3cret-metrics", 401),
        ("s3cret-metrics", 401),
        ("Bearer \xe4".encode("latin-1"), 401),
        ("Bearer s3cret-metrics", 200),
        ("bearer s3cret-metrics", 200),
    ],
)
def test_token(client, monkeypatch, caplog, header, code):
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(settings, "METRICS_TOKEN", "s3cret-metrics")

    response = client.get("/metrics", headers={"Authorization": header} if header else {})

    assert response.status_code == code
    if code == 401:
        assert response.headers["WWW-Authenticate"] == "Bearer"
        assert "http_requests" not in response.text
    assert "s3cret-metrics" not in caplog.text


def test_disabled(client, monkeypatch, scrape):
    with monkeypatch.context() as patch:
        patch.setattr(settings, "METRICS_ENABLED", False)
        patch.setattr(settings, "METRICS_TOKEN", "x")
        response = client.get("/metrics")
        client.get("/health")

    assert response.status_code == 404
    assert response.json() == client.get("/nothing-here").json()
    assert scrape()("http_requests_total", route="/health") is None  # nothing collected


def test_not_in_openapi(client):
    assert "/metrics" not in client.get("/openapi.json").json()["paths"]


def test_is_not_counted_logged_or_limited(client, scrape, caplog, monkeypatch):
    caplog.set_level(logging.INFO)
    for name in ("AUTH_RATE_LIMIT", "SEARCH_RATE_LIMIT"):
        monkeypatch.setattr(settings, name, 1)

    for _ in range(5):
        scraped = scrape()

    assert scraped("http_requests_total") is None
    assert scraped("http_requests_in_progress") == 0
    assert not [r for r in caplog.records if r.name.startswith("app")]


# --- HTTP ---


def test_route_templates(client, alice, scrape):
    id = str(uuid.uuid4())
    client.get(f"/documents/{id}", headers=alice)
    client.get("/nothing/here")
    client.get("/nothing/there")
    client.request("BREW", "/health")

    scraped = scrape()

    route = "/documents/{document_id}"
    assert scraped("http_requests_total", method="GET", route=route, status="404") == 1
    assert scraped("http_request_duration_seconds_count", method="GET", route=route) == 1
    assert scraped("http_requests_total", route="unmatched", status="404") == 2
    assert scraped("http_requests_total", method="other") == 1
    assert "BREW" not in scraped.text
    for secret in (id, "/nothing", "alice"):
        assert secret not in scraped.text


def test_in_progress(client, scrape, monkeypatch):
    seen = []
    monkeypatch.setattr(
        search_api,
        "get_cached_search",
        lambda *args: seen.append(metrics.HTTP_IN_PROGRESS._value.get()) or 1 / 0,
    )
    body = {"email": "a@example.com", "password": PASSWORD}
    client.post("/auth/register", json=body)
    login = client.post("/auth/login", data={"username": body["email"], "password": PASSWORD})
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    response = client.get("/search", params={"q": "apple"}, headers=headers)

    assert response.status_code == 500
    assert seen == [1]
    assert scrape()("http_requests_in_progress") == 0
    assert scrape()("http_requests_total", route="/search", status="500") == 1


def test_public_link_tokens_stay_secret(client, alice, scrape, monkeypatch):
    document_id = upload(client, alice)
    token = client.put(f"/documents/{document_id}/link", headers=alice).json()["token"]
    wrong = "some-Wrong-token"
    for path in (token, f"{token}/download", wrong, f"{token}/x/y", f"{wrong}/download"):
        client.get(f"/public/links/{path}")
    monkeypatch.setattr(settings, "PUBLIC_LINK_RATE_LIMIT", 1)
    assert client.get(f"/public/links/{token}").status_code == 429

    scraped = scrape()

    for secret in (token, *token.split("."), wrong, document_id, "notes.txt", "testclient"):
        assert secret not in scraped.text
    assert scraped("http_requests_total", route="/public/links/{token}", status="200") == 1
    assert scraped("public_link_requests_total", result="ok") == 2
    assert scraped("public_link_requests_total", result="not_found") == 2
    assert scraped("public_link_requests_total", result="rate_limited") == 1
    assert scraped("rate_limit_rejections_total", limiter="public_link") == 1
    assert scraped("http_requests_total", route="unmatched") == 1


def test_wrong_links_limit(client, scrape, monkeypatch):
    monkeypatch.setattr(settings, "PUBLIC_LINK_FAILURE_LIMIT", 1)
    for _ in range(3):
        client.get("/public/links/wrong")

    scraped = scrape()

    assert scraped("rate_limit_rejections_total", limiter="public_link_failure") == 2
    assert scraped("public_link_requests_total", result="rate_limited") == 2


ALLOWED_LABELS = {
    "method", "route", "status", "scope", "cache", "limiter", "breaker", "to", "operation",
    "outcome", "strategy", "sweeper", "code", "result", "action", "le",
}


def test_only_known_labels(client, alice, scrape):
    upload(client, alice)

    for sample in scrape().samples:
        assert set(sample.labels) <= ALLOWED_LABELS
    for metric in set(metrics.registry._names_to_collectors.values()):
        assert set(metric._labelnames) <= ALLOWED_LABELS


# --- Search ---


def test_search(client, alice, scrape, redis_server, monkeypatch):
    monkeypatch.setattr(search_api, "search_documents", lambda *args: ([], 0))

    def search(expected, **params):
        response = client.get("/search", params={"q": "apple", **params}, headers=alice)
        assert response.headers["X-Cache"] == expected

    search("MISS")
    search("HIT")
    search("HIT")
    search("MISS", scope="name")
    redis_server.connected = False
    search("BYPASS")

    scraped = scrape()
    for scope, cache, count in [
        ("all", "miss", 1), ("all", "hit", 2), ("name", "miss", 1), ("all", "bypass", 1),
    ]:
        assert scraped("search_requests_total", scope=scope, cache=cache) == count
    assert scraped("search_db_duration_seconds_count", scope="all") == 2
    assert scraped("search_db_duration_seconds_count", scope="name") == 1


# --- Resilience ---


def test_rate_limit(client, scrape, monkeypatch):
    monkeypatch.setattr(settings, "AUTH_RATE_LIMIT", 2)
    codes = [
        client.post("/auth/login", data={"username": "a", "password": "b"}).status_code
        for _ in range(4)
    ]

    assert codes[2:] == [429, 429]
    assert scrape()("rate_limit_rejections_total", limiter="login") == 2


def test_circuit_breaker(client, redis_client, redis_server, breaker, scrape):
    def ping():
        try:
            redis_client.ping()
        except Exception:
            pass

    def state():
        return scrape()("circuit_breaker_state", breaker="redis")

    assert state() == 0
    redis_server.connected = False
    for _ in range(breaker.failure_threshold + 3):
        ping()
    assert state() == 2
    errors = scrape()("redis_errors_total", operation="ping")
    assert errors == breaker.failure_threshold  # the others never reached Redis

    redis_server.connected = True
    breaker.clock.now += breaker.open_seconds
    with breaker.attempt():
        assert state() == 1
    assert state() == 0

    scraped = scrape()
    for to in ("open", "half_open", "closed"):
        assert scraped("circuit_breaker_transitions_total", breaker="redis", to=to) == 1


def test_pipeline_errors(redis_client, redis_server, scrape):
    redis_server.connected = False
    with pytest.raises(RedisConnectionError), redis_client.pipeline() as pipeline:
        pipeline.incr("x")
        pipeline.execute()

    assert scrape()("redis_errors_total", operation="pipeline") == 1


# --- Documents ---


@pytest.fixture
def process(client, alice, monkeypatch, db_sessionmaker, storage, redis_client, bus):
    """Upload a file and process it."""
    monkeypatch.setattr(documents, "SessionLocal", db_sessionmaker)
    monkeypatch.setattr(documents, "get_storage", lambda: storage)
    monkeypatch.setattr(documents, "get_redis", lambda: redis_client)
    monkeypatch.setattr(documents, "get_event_bus", lambda: bus)

    def run(data=b"hello", content_type=TXT):
        id = upload(client, alice, data, content_type, f"a.{'pdf' if content_type == PDF else 'txt'}")
        process_document(id)
        return id

    return run


@pytest.fixture
def with_ocr(monkeypatch):
    monkeypatch.setattr(settings, "OCR_ENABLED", True)
    monkeypatch.setattr(settings, "OCR_PREPROCESS", False)  # see test_ocr_photos.py
    texts = []
    monkeypatch.setattr(
        ocr.pytesseract, "image_to_string", lambda *args, **kwargs: texts.pop(0)
    )
    return texts


def test_documents(process, scrape):
    process()
    process(make_pdf(LONG_TEXT), PDF)
    failed_id = process(b"%PDF-1.4 broken", PDF)
    process_document(failed_id)  # it has failed already

    scraped = scrape()
    assert scraped("documents_processed_total", outcome="ready", method="text") == 2
    assert scraped("documents_processed_total", outcome="failed", method="text") == 1
    assert scraped("document_processing_duration_seconds_count", method="text") == 3
    assert scraped("document_processing_duration_seconds_sum") > 0
    assert scraped("ocr_pages_total") == 0
    buckets = scraped.labels("document_processing_duration_seconds_bucket", "le")
    assert "360.0" in buckets


def test_ocr(process, scrape, with_ocr):
    with_ocr += ["one", "two", "three", ""]
    process(make_scan("a", "b"), PDF)
    process(make_scan("a", ("text", LONG_TEXT)), PDF)
    process(make_scan("a"), PDF)

    scraped = scrape()
    assert scraped("documents_processed_total", outcome="ready", method="ocr") == 1
    assert scraped("documents_processed_total", outcome="ready", method="mixed") == 1
    assert scraped("documents_processed_total", outcome="failed", method="ocr") == 1
    assert scraped("document_processing_duration_seconds_count", method="ocr") == 2
    assert scraped("ocr_pages_total") == 4
    assert scraped("ocr_page_duration_seconds_count") == 4


def test_document_retries(process, scrape, storage, monkeypatch):
    def fail(*args, **kwargs):
        raise ConnectionError

    def retry(**kwargs):
        raise Retry

    monkeypatch.setattr(storage, "download", fail)
    monkeypatch.setattr(process_document, "retry", retry)
    with pytest.raises(Retry):
        process()
    monkeypatch.setattr(process_document, "max_retries", 0)
    process()

    scraped = scrape()
    assert scraped("document_task_retries_total") == 1
    assert scraped("documents_processed_total", outcome="failed", method="unknown") == 1


def test_sweeper(scrape, monkeypatch, db_sessionmaker):
    claimed = sweepers.Claimed(queue=[uuid.uuid4(), uuid.uuid4()])
    monkeypatch.setattr(sweepers, "SessionLocal", db_sessionmaker)
    monkeypatch.setattr(sweepers, "claim_documents", lambda db: claimed)
    monkeypatch.setattr(sweepers, "claim_deliveries", lambda db, lease: sweepers.Claimed())
    monkeypatch.setattr(process_document, "delay", lambda id: None)

    sweepers.sweep_stuck_documents()
    sweepers.sweep_webhook_deliveries()

    scraped = scrape()
    assert scraped("sweeper_requeues_total", sweeper="stuck_documents") == 2
    assert scraped("sweeper_requeues_total", sweeper="webhook_deliveries") == 0


# --- Looked up for each scrape ---


def test_queue_length(scrape, broker_client):
    assert scrape()("celery_queue_length") == 0

    broker_client.lpush("celery", "a", "b", "c")

    assert scrape()("celery_queue_length") == 3


def test_queue_length_without_redis(scrape, redis_server):
    redis_server.connected = False

    scraped = scrape()

    assert scraped("celery_queue_length") is None
    assert scraped("websocket_connections") == 0
    assert scraped("documents_in_status", status="ready") == 0


@pytest.fixture
def clock(monkeypatch):
    time = {"now": 1000.0}
    monkeypatch.setattr(state_metrics, "monotonic", lambda: time["now"])
    return time


def test_documents_in_status(client, alice, scrape, clock):
    upload(client, alice)
    scraped = scrape()
    assert scraped("documents_in_status", status="processing") == 1
    assert scraped("documents_in_status", status="ready") == 0
    assert scraped("documents_in_status", status="failed") == 0

    upload(client, alice, name="other.txt")
    clock["now"] += 14
    assert scrape()("documents_in_status", status="processing") == 1
    clock["now"] += 1
    assert scrape()("documents_in_status", status="processing") == 2


def test_documents_in_status_without_database(scrape, clock, monkeypatch):
    calls = []

    def fail(db):
        calls.append(db)
        raise OperationalError("", {}, Exception())

    with monkeypatch.context() as patch:
        patch.setattr(state_metrics, "count_statuses", fail)
        for _ in range(2):
            assert scrape()("documents_in_status") is None
    assert len(calls) == 1

    clock["now"] += 15
    assert scrape()("documents_in_status") == 0


# --- WebSockets and webhooks ---


def test_websockets(client, alice, scrape):
    token = alice["Authorization"].split()[1]
    with client:
        with client.websocket_connect("/ws/notifications") as websocket:
            websocket.send_json({"type": "auth", "token": token})
            websocket.receive_json()
            assert scrape()("websocket_connections") == 1
        with client.websocket_connect("/ws/notifications") as websocket:
            websocket.send_json({"type": "auth", "token": "wrong"})
            assert websocket.receive()["code"] == 4401
        with client.websocket_connect("/ws/notifications") as websocket:
            websocket.send_json({"type": "auth", "token": token})
            websocket.receive_json()
            websocket.close(4999)  # chosen by the client

        scraped = scrape()
    assert scraped("websocket_connections") == 0
    assert scraped("websocket_closes_total", code="1000") == 1
    assert scraped("websocket_closes_total", code="4401") == 1
    assert scraped("websocket_closes_total", code="other") == 1


@pytest.mark.parametrize(
    ("outcome", "label"),
    [
        (webhooks.Outcome(success=True), "success"),
        (webhooks.Outcome(retry=True, error="x"), "retry"),
        (webhooks.Outcome(error="x"), "failed"),
    ],
)
def test_webhooks(scrape, db_sessionmaker, monkeypatch, outcome, label):
    delivery = WebhookDelivery(
        id=uuid.uuid4(), endpoint_id=uuid.uuid4(), event_id=uuid.uuid4(),
        event_type="webhook.test", payload={},
    )
    delivery_id = delivery.id
    with db_sessionmaker.begin() as db:
        user = User(id=uuid.uuid4(), email="a@example.com", password_hash="x")
        db.add(user)
        db.flush()
        db.add(
            WebhookEndpoint(
                id=delivery.endpoint_id, owner_id=user.id,
                url="https://hooks.example.com/", secret="x", events=[],
            )
        )
        db.flush()
        db.add(delivery)
    monkeypatch.setattr(webhooks, "SessionLocal", db_sessionmaker)
    monkeypatch.setattr(webhooks, "send", lambda *args: outcome)

    webhooks.attempt_delivery(delivery_id)
    webhooks.attempt_delivery(delivery_id)  # it's not due

    scraped = scrape()
    assert scraped("webhook_deliveries_total") == 1
    assert scraped("webhook_deliveries_total", outcome=label) == 1
    assert scraped("webhook_delivery_duration_seconds_count") == 1


def test_audit_events(client, alice, scrape):
    upload(client, alice)

    assert scrape()("audit_events_total", action="document.uploaded") == 1


# --- The worker ---


@pytest.fixture
def servers(monkeypatch):
    calls = []
    monkeypatch.setattr(
        metrics, "start_http_server", lambda port, **kwargs: calls.append((port, kwargs))
    )
    return calls


def test_worker_server(servers, monkeypatch):
    assert celery_module.start_metrics_server in [
        ref() for _, ref in get_receivers(worker_ready)
    ]

    celery_module.start_metrics_server()

    assert servers == [(9101, {"addr": "127.0.0.1", "registry": metrics.registry})]


def get_receivers(signal):
    return [(key, receiver) for key, receiver in signal.receivers]


def test_worker_server_disabled(servers, monkeypatch):
    monkeypatch.setattr(settings, "METRICS_ENABLED", False)

    celery_module.start_metrics_server()

    assert servers == []


def test_worker_starts_if_the_port_is_in_use(monkeypatch, caplog):
    def fail(*args, **kwargs):
        raise OSError("port in use")

    monkeypatch.setattr(metrics, "start_http_server", fail)

    celery_module.start_metrics_server()

    assert "port in use" in caplog.text


# --- Several processes (the prefork pool) ---

ROOT = Path(__file__).parent.parent

# Each run stands for one process of a worker. Its process id is the first argument.
RECORD = """
import sys
from prometheus_client import values
values.ValueClass = values.MultiProcessValue(lambda: int(sys.argv[1]))
import prometheus_client.metrics
prometheus_client.metrics.values.ValueClass = values.ValueClass
from app.core import metrics
metrics.inc(metrics.DOCUMENTS_PROCESSED, 2, outcome="ready", method="text")
metrics.observe(metrics.DOCUMENT_DURATION, 3, method="text")
metrics.set_gauge(metrics.BREAKER_STATE, int(sys.argv[2]), breaker="redis")
"""


@pytest.fixture
def multiprocess(tmp_path, monkeypatch):
    """Like a worker with PROMETHEUS_MULTIPROC_DIR and the processes 1001 and 1002."""
    folder = tmp_path / "metrics"  # doesn't exist yet
    env = {**os.environ, "PROMETHEUS_MULTIPROC_DIR": str(folder)}
    for pid, state in (("1001", "0"), ("1002", "2")):
        subprocess.run(
            [sys.executable, "-c", RECORD, pid, state], cwd=ROOT, env=env, check=True
        )
    processes = tmp_path / "proc"
    for pid in ("1001", "1002"):
        (processes / pid).mkdir(parents=True)
    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", str(folder))
    monkeypatch.setattr(metrics, "PROCESSES", processes)
    return folder


def test_without_the_variable_the_normal_registry_is_used(monkeypatch):
    assert metrics.get_worker_registry() is metrics.registry

    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", "")
    assert metrics.get_worker_registry() is metrics.registry
    metrics.clear_multiprocess_files()


def test_numbers_of_all_processes_are_added(multiprocess):
    registry = metrics.get_worker_registry()

    assert registry is not metrics.registry
    get = registry.get_sample_value
    labels = {"outcome": "ready", "method": "text"}
    assert get("documents_processed_total", labels) == 4
    assert get("document_processing_duration_seconds_count", {"method": "text"}) == 2
    # Without a pid, which would be a label with endless values
    assert get("circuit_breaker_state", {"breaker": "redis"}) == 2
    assert get("http_requests_in_progress") == 0


def test_gauges_of_dead_processes_disappear(multiprocess):
    (metrics.PROCESSES / "1002").rmdir()

    get = metrics.get_worker_registry().get_sample_value

    assert get("circuit_breaker_state", {"breaker": "redis"}) == 0
    labels = {"outcome": "ready", "method": "text"}
    assert get("documents_processed_total", labels) == 4  # counters stay


def test_files_are_cleared_at_startup(multiprocess):
    assert celery_module.clear_metrics in [
        ref() for _, ref in get_receivers(worker_init)
    ]
    (multiprocess / "other.txt").touch()
    assert len(list(multiprocess.glob("*.db"))) > 0

    celery_module.clear_metrics()

    assert [file.name for file in multiprocess.iterdir()] == ["other.txt"]


def test_worker_server_with_several_processes(multiprocess, servers):
    celery_module.start_metrics_server()

    ((_, kwargs),) = servers
    labels = {"outcome": "ready", "method": "text"}
    assert kwargs["registry"].get_sample_value("documents_processed_total", labels) == 4


def test_all_gauges_have_a_mode():
    for metric in set(metrics.registry._names_to_collectors.values()):
        if isinstance(metric, Gauge):
            assert metric._multiprocess_mode in ("livesum", "livemax")


# --- Settings ---

SAFE = {
    "APP_ENV": "production",
    "SECRET_KEY": "k9" * 20,
    "POSTGRES_PASSWORD": "a-strong-one",
    "S3_SECRET_KEY": "a-strong-one",
    "REDIS_PASSWORD": "k9" * 8,
    "DEBUG": False,
}


@pytest.mark.parametrize("token", [None, "", "  "])
def test_production_requires_token(token):
    unsafe = Settings(_env_file=None, **SAFE, METRICS_TOKEN=token)

    with pytest.raises(InsecureSettingsError, match="METRICS_TOKEN"):
        validate_production_settings(unsafe)

    validate_production_settings(unsafe.model_copy(update={"METRICS_ENABLED": False}))
    validate_production_settings(unsafe.model_copy(update={"METRICS_TOKEN": "k9" * 12}))
    validate_production_settings(unsafe.model_copy(update={"APP_ENV": "development"}))


def test_invalid_port():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, METRICS_WORKER_PORT=70000)


# --- Failures ---


def test_failures_do_not_matter(client, alice, process, monkeypatch, scrape):
    class Broken:
        def __getattr__(self, name):
            raise RuntimeError("broken metric")

    for name, value in vars(metrics).items():
        if name.isupper():
            assert value is not None
            monkeypatch.setattr(metrics, name, Broken())

    id = process()

    assert client.get(f"/documents/{id}", headers=alice).json()["status"] == "ready"
    assert client.get("/public/links/wrong").status_code == 404
    assert client.get("/metrics").status_code == 200


# --- The dashboard ---


def test_dashboard_only_uses_existing_metrics(scrape):
    dashboard = json.loads(
        (OBSERVABILITY / "grafana" / "dashboards" / "docuvault.json").read_text("utf-8")
    )
    panels = [panel for panel in dashboard["panels"] if panel["type"] != "row"]
    known = set(scrape().text.split()) | {
        sample + suffix
        for sample in metrics.registry._names_to_collectors
        for suffix in ("", "_total", "_bucket")
    }

    assert dashboard["title"] == "DocuVault Overview"
    assert len({panel["id"] for panel in dashboard["panels"]}) == len(dashboard["panels"])
    for panel in panels:
        assert panel["description"] and panel["title"]
        for target in panel["targets"]:
            for name in find_metric_names(target["expr"]):
                assert name in known, name


def find_metric_names(expression):
    return re.findall(r"[a-z_]+(?=\{|\[)", re.sub(r'"[^"]*"', "", expression))
