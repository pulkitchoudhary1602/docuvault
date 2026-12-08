"""Prometheus metrics: what is measured, and helpers to do it.

The rest of the app only calls inc(), observe(), set_gauge() and timer(). They do nothing if
metrics are disabled, and never raise.

Labels must have few possible values, because each combination is stored as its own time
series. Never use ids, emails, filenames, tokens, IP addresses or URLs.

With the prefork pool, a worker consists of several processes. If the environment variable
PROMETHEUS_MULTIPROC_DIR is set, each of them writes its numbers into files in that folder, and
the main process adds them up (the "multiprocess mode" of prometheus_client).
"""

import logging
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from prometheus_client import (
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    disable_created_metrics,
    start_http_server,
)
from prometheus_client.multiprocess import MultiProcessCollector, mark_process_dead

from app.core.config import settings

logger = logging.getLogger(__name__)

disable_created_metrics()  # an extra "_created" series for each counter, rarely useful
registry = CollectorRegistry()

PROCESSES = Path("/proc")  # on Linux, it has a folder for each running process


def get_multiprocess_dir() -> Path | None:
    # Not in our settings, because prometheus_client reads the variable itself.
    path = os.environ.get("PROMETHEUS_MULTIPROC_DIR")
    return Path(path) if path else None


if multiprocess_dir := get_multiprocess_dir():
    # Must exist before the first metric is created.
    multiprocess_dir.mkdir(parents=True, exist_ok=True)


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
    "http_requests_in_progress",
    "HTTP requests being handled",
    registry=registry,
    multiprocess_mode="livesum",  # the total of all running processes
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
    multiprocess_mode="livemax",  # the worst of all running processes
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
    "Time of reading one page, with all attempts",
    buckets=(0.25, 0.5, 1, 2, 4, 8, 15, 30, 60, 120),
)
OCR_ATTEMPTS = _counter("ocr_attempts_total", "Attempts to read a page", "strategy")
OCR_PAGE_OUTCOME = _counter(
    "ocr_page_outcome_total",
    "Pages read with OCR (text, low_confidence or empty)",
    "outcome",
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


class LiveCollector(MultiProcessCollector):
    """Leaves out the gauges of processes that have ended, also if they were killed."""

    def collect(self):
        if PROCESSES.is_dir():
            for file in Path(self._path).glob("gauge_live*.db"):
                pid = file.stem.rpartition("_")[2]
                if not (PROCESSES / pid).exists():
                    mark_process_dead(pid, self._path)
        return super().collect()


def clear_multiprocess_files() -> None:
    """Forget the numbers of an earlier run. Call it before there are child processes."""
    directory = get_multiprocess_dir()
    if directory is None:
        return
    for file in directory.glob("*.db"):
        try:
            file.unlink()
        except OSError as exc:
            logger.warning("Could not delete %s: %s", file, exc)


def get_worker_registry() -> CollectorRegistry:
    """The registry with the numbers of the whole worker."""
    directory = get_multiprocess_dir()
    if directory is None:
        return registry
    combined = CollectorRegistry()
    LiveCollector(combined, path=str(directory))
    return combined


def start_worker_server() -> None:
    """Let Prometheus get the worker's metrics. It's a separate process with its own."""
    if not settings.METRICS_ENABLED:
        return
    host, port = settings.METRICS_WORKER_HOST, settings.METRICS_WORKER_PORT
    try:
        start_http_server(port, addr=host, registry=get_worker_registry())
    except Exception as exc:  # for example, the port is in use
        logger.warning("No metrics: could not listen on %s:%s: %s", host, port, exc)
    else:
        logger.info("Metrics are on %s:%s", host, port)
