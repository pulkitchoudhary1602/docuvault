"""Prometheus metrics: what is measured, and helpers to do it.

The rest of the app only calls inc(), observe(), set_gauge() and timer(). They do nothing if
metrics are disabled, and never raise.

Labels must have few possible values, because each combination is stored as its own time
series. Never use ids, emails, filenames, tokens, IP addresses or URLs.
"""

import logging
import time
from collections.abc import Iterator
from contextlib import contextmanager

from prometheus_client import (
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    disable_created_metrics,
    start_http_server,
)

from app.core.config import settings

logger = logging.getLogger(__name__)

disable_created_metrics()  # an extra "_created" series for each counter, rarely useful
registry = CollectorRegistry()


def _counter(name: str, description: str, *labels: str) -> Counter:
    return Counter(name, description, labels, registry=registry)


def _histogram(
    name: str, description: str, *labels: str, buckets: tuple[float, ...]
) -> Histogram:
    return Histogram(name, description, labels, buckets=buckets, registry=registry)


# --- HTTP ---

HTTP_REQUESTS = _counter(
    "http_requests_total", "Finished HTTP requests", "method", "route", "status"
)
HTTP_DURATION = _histogram(
    "http_request_duration_seconds",
    "Time until the response was sent",
    "method",
    "route",
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
)
HTTP_IN_PROGRESS = Gauge(
    "http_requests_in_progress", "HTTP requests being handled", registry=registry
)

# --- Search ---

SEARCH_REQUESTS = _counter(
    "search_requests_total",
    "Searches, by whether the result was cached (hit, miss or bypass)",
    "scope",
    "cache",
)
SEARCH_DB_DURATION = _histogram(
    "search_db_duration_seconds",
    "Time of searching in the database",
    "scope",
    buckets=(0.002, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5),
)

# --- Resilience ---

RATE_LIMIT_REJECTIONS = _counter(
    "rate_limit_rejections_total", "Requests rejected with 429", "limiter"
)
BREAKER_STATE = Gauge(
    "circuit_breaker_state",
    "0 is closed (normal), 1 is half_open, 2 is open",
    ["breaker"],
    registry=registry,
)
BREAKER_TRANSITIONS = _counter(
    "circuit_breaker_transitions_total", "Changes of the state", "breaker", "to"
)
REDIS_ERRORS = _counter(
    "redis_errors_total",
    "Failed Redis commands, without those rejected by the circuit breaker",
    "operation",
)

# --- Documents ---

DOCUMENTS_PROCESSED = _counter(
    "documents_processed_total",
    "Documents that became ready or failed",
    "outcome",
    "method",
)
DOCUMENT_DURATION = _histogram(
    "document_processing_duration_seconds",
    "Time of processing a document, without waiting in the queue",
    "method",
    buckets=(0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120, 240, 360, 600),
)
DOCUMENT_RETRIES = _counter(
    "document_task_retries_total", "Processing that is tried again after an error"
)
OCR_PAGES = _counter("ocr_pages_total", "Pages read with OCR")
OCR_PAGE_DURATION = _histogram(
    "ocr_page_duration_seconds",
    "Time of Tesseract for one page",
    buckets=(0.25, 0.5, 1, 2, 4, 8, 15, 30, 60, 120),
)
SWEEPER_REQUEUES = _counter(
    "sweeper_requeues_total", "Lost work that a sweeper queued again", "sweeper"
)

# --- WebSockets and webhooks ---

WEBSOCKET_CLOSES = _counter("websocket_closes_total", "Closed WebSockets", "code")
WEBHOOK_DELIVERIES = _counter(
    "webhook_deliveries_total",
    "Attempts to send a webhook (success, retry or failed)",
    "outcome",
)
WEBHOOK_DURATION = _histogram(
    "webhook_delivery_duration_seconds",
    "Time of one attempt",
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30),
)

# --- Links and audit log ---

PUBLIC_LINK_REQUESTS = _counter(
    "public_link_requests_total",
    "Requests for public links (ok, not_found or rate_limited)",
    "result",
)
AUDIT_EVENTS = _counter("audit_events_total", "Events added to the audit log", "action")


# --- Helpers. "/" keeps the parameter names free for labels. ---


def _labeled(metric, labels: dict[str, object]):
    return metric.labels(**labels) if labels else metric


def inc(metric: Counter | Gauge, amount: float = 1, /, **labels: object) -> None:
    if not settings.METRICS_ENABLED:
        return
    try:
        _labeled(metric, labels).inc(amount)
    except Exception:
        logger.debug("Could not record a metric", exc_info=True)


def observe(metric: Histogram, value: float, /, **labels: object) -> None:
    if not settings.METRICS_ENABLED:
        return
    try:
        _labeled(metric, labels).observe(value)
    except Exception:
        logger.debug("Could not record a metric", exc_info=True)


def set_gauge(metric: Gauge, value: float, /, **labels: object) -> None:
    if not settings.METRICS_ENABLED:
        return
    try:
        _labeled(metric, labels).set(value)
    except Exception:
        logger.debug("Could not record a metric", exc_info=True)


@contextmanager
def timer(metric: Histogram, /, **labels: object) -> Iterator[None]:
    """Measure the time of a block, also if it fails."""
    start = time.perf_counter()
    try:
        yield
    finally:
        observe(metric, time.perf_counter() - start, **labels)


def start_worker_server() -> None:
    """Let Prometheus get the worker's metrics. It's a separate process with its own."""
    if not settings.METRICS_ENABLED:
        return
    host, port = settings.METRICS_WORKER_HOST, settings.METRICS_WORKER_PORT
    try:
        start_http_server(port, addr=host, registry=registry)
    except Exception as exc:  # for example, the port is in use
        logger.warning("No metrics: could not listen on %s:%s: %s", host, port, exc)
    else:
        logger.info("Metrics are on %s:%s", host, port)
