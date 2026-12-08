"""Metrics that aren't counted as things happen, but looked up for each scrape."""

import asyncio
import logging
from collections.abc import Awaitable
from time import monotonic
from typing import Any

from prometheus_client import CollectorRegistry, generate_latest
from prometheus_client.core import GaugeMetricFamily
from redis import Redis
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.deadline import run_with_deadline
from app.models import Document
from app.services.connections import manager
from app.tasks.celery_app import celery_app

logger = logging.getLogger(__name__)

STATUSES = ("processing", "ready", "failed")
STATUS_CACHE_SECONDS = 15
LOOKUP_SECONDS = 2  # Prometheus gives up after 8


class StatusCache:
    """Remembers the counts, so that scrapes don't burden the database."""

    def __init__(self) -> None:
        self._expires_at: float | None = None
        self._counts: dict[str, int] | None = None  # None: the query failed

    async def get(self, make_session: sessionmaker[Session]) -> dict[str, int] | None:
        if self._expires_at is None or monotonic() >= self._expires_at:

            def look_up() -> dict[str, int]:
                with make_session() as db:
                    return count_statuses(db)

            # Failures are remembered too, to not keep a broken database busy.
            self._counts = await attempt(
                run_with_deadline("metrics-postgres", look_up, LOOKUP_SECONDS)
            )
            self._expires_at = monotonic() + STATUS_CACHE_SECONDS
        return self._counts


status_cache = StatusCache()


async def attempt(lookup: Awaitable[Any]) -> Any:
    """Return None on errors. One missing metric must not hide all the others."""
    try:
        return await lookup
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


async def generate_state_metrics(
    make_session: sessionmaker[Session], broker: Redis
) -> bytes:
    families = [
        GaugeMetricFamily(
            "websocket_connections", "Open WebSockets", value=manager.total()
        )
    ]
    queue = celery_app.conf.task_default_queue
    length, counts = await asyncio.gather(
        attempt(
            run_with_deadline("metrics-redis", lambda: broker.llen(queue), LOOKUP_SECONDS)
        ),
        status_cache.get(make_session),
    )
    if length is not None:
        families.append(
            GaugeMetricFamily(
                "celery_queue_length", "Tasks waiting for a worker", value=length
            )
        )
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
