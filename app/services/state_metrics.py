"""Metrics that aren't counted as things happen, but looked up for each scrape."""

import logging
import threading
from collections.abc import Callable
from time import monotonic
from typing import Any

from prometheus_client import CollectorRegistry, generate_latest
from prometheus_client.core import GaugeMetricFamily
from redis import Redis
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Document
from app.services.connections import manager
from app.tasks.celery_app import celery_app

logger = logging.getLogger(__name__)

STATUSES = ("processing", "ready", "failed")
STATUS_CACHE_SECONDS = 15


class StatusCache:
    """Remembers the counts, so that scrapes don't burden the database."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._expires_at: float | None = None
        self._counts: dict[str, int] | None = None  # None: the query failed

    def get(self, db: Session) -> dict[str, int] | None:
        with self._lock:
            if self._expires_at is None or monotonic() >= self._expires_at:
                # Failures are remembered too, to not keep a broken database busy.
                self._counts = attempt(lambda: count_statuses(db))
                self._expires_at = monotonic() + STATUS_CACHE_SECONDS
            return self._counts


status_cache = StatusCache()


def attempt(function: Callable[[], Any]) -> Any:
    """Return None on errors. One missing metric must not hide all the others."""
    try:
        return function()
    except Exception as exc:
        logger.debug("Could not look up a metric: %s", exc)
        return None


def count_statuses(db: Session) -> dict[str, int]:
    rows = db.execute(select(Document.status, func.count()).group_by(Document.status))
    return dict.fromkeys(STATUSES, 0) | {status: count for status, count in rows}


class Families:
    """What a registry needs to turn metrics into text."""

    def __init__(self, families: list[GaugeMetricFamily]) -> None:
        self.families = families

    def collect(self) -> list[GaugeMetricFamily]:
        return self.families


def generate_state_metrics(db: Session, broker: Redis) -> bytes:
    families = [
        GaugeMetricFamily(
            "websocket_connections", "Open WebSockets", value=manager.total()
        )
    ]
    length = attempt(lambda: broker.llen(celery_app.conf.task_default_queue))
    if length is not None:
        families.append(
            GaugeMetricFamily(
                "celery_queue_length", "Tasks waiting for a worker", value=length
            )
        )
    counts = status_cache.get(db)
    if counts is not None:
        family = GaugeMetricFamily(
            "documents_in_status", "Documents by status", labels=["status"]
        )
        for status, count in counts.items():
            family.add_metric([status], count)
        families.append(family)

    registry = CollectorRegistry()
    registry.register(Families(families))
    return generate_latest(registry)
