"""Limits how many requests are handled at the same time."""

import asyncio
from collections.abc import AsyncGenerator

from fastapi import HTTPException, status

from app.core.config import settings

RETRY_AFTER_SECONDS = 5

slots = asyncio.Semaphore(settings.MAX_CONCURRENT_REQUESTS)


async def request_slot() -> AsyncGenerator[None, None]:
    """FastAPI dependency: waits until it's this request's turn, or answers with 503.

    Every step of a request needs a thread, and there are 40. Without this limit, requests that
    have a database connection would wait for a thread, while all the threads wait for a
    connection. When the database is slow or hangs, the app would come to a standstill, and
    stay there for as long as new requests come in.
    """
    try:
        async with asyncio.timeout(settings.REQUEST_QUEUE_TIMEOUT_SECONDS):
            await slots.acquire()
    except TimeoutError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Too busy, try again later",
            headers={"Retry-After": str(RETRY_AFTER_SECONDS)},
        ) from exc
    try:
        yield
    finally:
        slots.release()
