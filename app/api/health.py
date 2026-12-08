import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request, Response, status
from pydantic import BaseModel
from redis import Redis
from sqlalchemy import text

from app.core.circuit_breaker import CircuitOpenError, State
from app.core.config import settings
from app.core.deadline import run_with_deadline
from app.core.redis import get_redis, get_redis_breaker
from app.db.session import engine
from app.services.storage import StorageService, get_storage

logger = logging.getLogger(__name__)

router = APIRouter(tags=["health"])

CHECK_TIMEOUT_SECONDS = 2


class CheckResult(BaseModel):
    status: Literal["up", "down"]
    latency_ms: float
    circuit: State | None = None  # only for Redis


class Readiness(BaseModel):
    status: Literal["ok", "degraded", "unavailable", "shutting_down"]
    checks: dict[str, CheckResult]


class ReadinessCache:
    """Remembers the result, so that many requests can't keep the services busy."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._expires_at = 0.0
        self._result: Readiness | None = None

    async def get(self, check: Callable[[], Awaitable[Readiness]]) -> Readiness:
        async with self._lock:  # simultaneous requests wait for the same check
            if self._result is None or time.monotonic() >= self._expires_at:
                self._result = await check()
                self._expires_at = time.monotonic() + settings.READINESS_CACHE_SECONDS
            return self._result


readiness_cache = ReadinessCache()


# These are async because others would need one of the threads that handle requests. When those
# are all busy, we still want to know why.
async def get_redis_client() -> Redis:
    return get_redis()


async def get_storage_factory() -> Callable[[], StorageService]:
    return get_storage  # the first call is slow


@router.get("/health")
async def health():
    """Liveness: is the process running? Must not depend on anything else."""
    return {"status": "ok"}


@router.get(
    "/health/ready",
    response_model=Readiness,
    response_model_exclude_none=True,
    responses={503: {"model": Readiness}},
)
async def ready(
    request: Request,
    response: Response,
    redis: Annotated[Redis, Depends(get_redis_client)],
    storage_factory: Annotated[
        Callable[[], StorageService], Depends(get_storage_factory)
    ],
):
    """Readiness: can it handle requests right now?"""
    if getattr(request.app.state, "shutting_down", False):
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return Readiness(status="shutting_down", checks={})

    readiness = await readiness_cache.get(
        lambda: check_services(redis, storage_factory)
    )
    if readiness.status == "unavailable":
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return readiness


async def check_services(
    redis: Redis, storage_factory: Callable[[], StorageService]
) -> Readiness:
    postgres_result, redis_result, storage_result = await asyncio.gather(
        run_check("postgres", ping_postgres),
        # If the circuit is open, this fails without calling Redis.
        run_check("redis", redis.ping),
        run_check("storage", lambda: storage_factory().ping()),
    )
    redis_result.circuit = get_redis_breaker().state
    if "down" in (postgres_result.status, storage_result.status):
        overall = "unavailable"
    elif redis_result.status == "down":
        overall = "degraded"  # the app works without Redis, so keep it running
    else:
        overall = "ok"
    return Readiness(
        status=overall,
        checks={
            "postgres": postgres_result,
            "redis": redis_result,
            "storage": storage_result,
        },
    )


def ping_postgres() -> None:
    with engine.connect() as connection:
        connection.execute(text("SELECT 1"))


async def run_check(name: str, check: Callable[[], object]) -> CheckResult:
    start = time.perf_counter()
    try:
        await run_with_deadline(f"health-{name}", check, CHECK_TIMEOUT_SECONDS)
        result = "up"
    except Exception as exc:
        if not isinstance(exc, CircuitOpenError):  # the breaker has logged that already
            logger.warning(
                "Readiness check: %s is down (%s)", name, type(exc).__name__
            )
        result = "down"
    latency_ms = round((time.perf_counter() - start) * 1000, 1)
    return CheckResult(status=result, latency_ms=latency_ms)
