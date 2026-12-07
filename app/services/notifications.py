"""Sends events to users in real time.

publish_event() puts an event on the event bus. The WebSocket endpoint subscribes to the
bus and forwards the events to the browser.
"""

import asyncio
import json
import logging
import threading
import uuid
from abc import ABC, abstractmethod
from collections import defaultdict
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager, suppress
from datetime import datetime, timezone
from functools import lru_cache
from typing import Any

from redis.asyncio import Redis as AsyncRedis
from redis.asyncio.client import PubSub
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff

from app.core.config import settings
from app.core.redis import REDIS_ERRORS, get_redis

logger = logging.getLogger(__name__)

DOCUMENT_PROCESSED = "document.processed"
DOCUMENT_SHARED = "document.shared"
DOCUMENT_SHARE_REVOKED = "document.share_revoked"


class EventBus(ABC):
    @abstractmethod
    def publish(self, user_id: uuid.UUID, message: str) -> None:
        """Send a message to all of the user's subscriptions."""

    @abstractmethod
    def subscribe(
        self, user_id: uuid.UUID
    ) -> AbstractAsyncContextManager[AsyncIterator[str]]:
        """Use as `async with bus.subscribe(user_id) as messages`."""


class RedisEventBus(EventBus):
    """Uses Redis pub/sub, so it works between processes (worker and API)."""

    def publish(self, user_id: uuid.UUID, message: str) -> None:
        get_redis().publish(self._channel(user_id), message)

    @asynccontextmanager
    async def subscribe(self, user_id: uuid.UUID) -> AsyncIterator[AsyncIterator[str]]:
        client = AsyncRedis.from_url(
            settings.REDIS_CACHE_URL,
            decode_responses=True,
            socket_connect_timeout=1,
            socket_timeout=None,  # events can be hours apart
            health_check_interval=30,
            # Don't reconnect silently: events in between would be lost.
            retry=Retry(NoBackoff(), 0),
        )
        async with client, client.pubsub() as pubsub:
            await pubsub.subscribe(self._channel(user_id))
            # Redis confirms with a message. Events after that are never missed.
            if await pubsub.get_message(timeout=2) is None:
                raise ConnectionError("Redis did not confirm the subscription")
            try:
                yield self._messages(pubsub)
            finally:
                with suppress(*REDIS_ERRORS):
                    await pubsub.unsubscribe()

    @staticmethod
    async def _messages(pubsub: PubSub) -> AsyncIterator[str]:
        while True:
            # Returns None after the timeout; calling it again runs the health check.
            message = await pubsub.get_message(
                ignore_subscribe_messages=True, timeout=15
            )
            if message is not None:
                yield message["data"]

    @staticmethod
    def _channel(user_id: uuid.UUID) -> str:
        return f"notifications:{user_id}"


class InMemoryEventBus(EventBus):
    """For tests: works without Redis, inside one process."""

    def __init__(self) -> None:
        self.published: list[tuple[uuid.UUID, dict[str, Any]]] = []
        self._subscribers: dict[
            uuid.UUID, list[tuple[asyncio.AbstractEventLoop, asyncio.Queue[str]]]
        ] = defaultdict(list)
        self._lock = threading.Lock()

    def publish(self, user_id: uuid.UUID, message: str) -> None:
        with self._lock:
            self.published.append((user_id, json.loads(message)))
            # publish() may run in another thread than the subscriber's event loop.
            for loop, queue in self._subscribers[user_id]:
                loop.call_soon_threadsafe(queue.put_nowait, message)

    @asynccontextmanager
    async def subscribe(self, user_id: uuid.UUID) -> AsyncIterator[AsyncIterator[str]]:
        queue: asyncio.Queue[str] = asyncio.Queue()
        subscriber = (asyncio.get_running_loop(), queue)
        with self._lock:
            self._subscribers[user_id].append(subscriber)
        try:
            yield self._messages(queue)
        finally:
            with self._lock:
                self._subscribers[user_id].remove(subscriber)

    @staticmethod
    async def _messages(queue: asyncio.Queue[str]) -> AsyncIterator[str]:
        while True:
            yield await queue.get()


@lru_cache
def get_event_bus() -> EventBus:
    """FastAPI dependency, also used by the worker. Tests replace it."""
    return RedisEventBus()


def make_event(type: str, data: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(uuid.uuid4()),
        "type": type,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "data": data,
    }


def publish_event(
    bus: EventBus, user_id: uuid.UUID, type: str, data: dict[str, Any]
) -> dict[str, Any]:
    """Send an event to a user's WebSockets, and return the event.

    Never raises: notifications are not essential.
    """
    event = make_event(type, data)
    try:
        bus.publish(user_id, json.dumps(event))
    except Exception as exc:
        logger.warning("Could not publish %s event: %s", type, exc)
    return event
