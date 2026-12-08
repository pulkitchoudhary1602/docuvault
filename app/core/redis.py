"""Access to Redis. Everything goes through a circuit breaker, see circuit_breaker.py."""

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache

from redis import Redis
from redis.asyncio import Redis as AsyncRedis
from redis.asyncio.retry import Retry as AsyncRetry
from redis.backoff import NoBackoff
from redis.client import Pipeline
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import RedisError
from redis.exceptions import TimeoutError as RedisTimeoutError
from redis.retry import Retry

from app.core import metrics
from app.core.circuit_breaker import CircuitBreaker, CircuitOpenError
from app.core.config import settings

# What to catch when Redis is unreachable.
REDIS_ERRORS = (RedisError, OSError, CircuitOpenError)

# Created here and not on first use, so that threads can't end up with different ones.
_breaker = CircuitBreaker(
    "redis",
    failure_threshold=settings.REDIS_BREAKER_FAILURE_THRESHOLD,
    open_seconds=settings.REDIS_BREAKER_OPEN_SECONDS,
    # Not all of RedisError: an error sent by Redis means that Redis is up.
    failure_types=(RedisConnectionError, RedisTimeoutError, OSError),
)


def get_redis_breaker() -> CircuitBreaker:
    return _breaker


@contextmanager
def count_errors(operation: str) -> Iterator[None]:
    try:
        yield
    except (RedisError, OSError):
        metrics.inc(metrics.REDIS_ERRORS, operation=operation)
        raise


class BreakerPipeline(Pipeline):
    def execute(self, raise_on_error: bool = True) -> list:
        with count_errors("pipeline"):
            return get_redis_breaker().call(super().execute, raise_on_error)


class BreakerMixin:
    """Makes a Redis client use the circuit breaker. The tests add it to FakeRedis."""

    def execute_command(self, *args, **options):
        with count_errors(str(args[0]).lower()):  # the name of the command, like "get"
            return get_redis_breaker().call(super().execute_command, *args, **options)

    def pipeline(self, transaction=True, shard_hint=None) -> BreakerPipeline:
        return BreakerPipeline(
            self.connection_pool, self.response_callbacks, transaction, shard_hint
        )


class BreakerRedis(BreakerMixin, Redis):
    pass


@lru_cache
def get_redis() -> Redis:
    """FastAPI dependency: one shared client. It connects on first use."""
    return BreakerRedis.from_url(
        settings.redis_cache_url,
        decode_responses=True,
        # Give up quickly: the app works without Redis, so don't keep users waiting.
        socket_connect_timeout=settings.REDIS_SOCKET_TIMEOUT_SECONDS,
        socket_timeout=settings.REDIS_SOCKET_TIMEOUT_SECONDS,
        retry=Retry(NoBackoff(), 0),
    )


@lru_cache
def get_broker_redis() -> Redis:
    """FastAPI dependency: the task queue's database. Not behind the circuit breaker."""
    return Redis.from_url(
        settings.redis_url,
        socket_connect_timeout=settings.REDIS_SOCKET_TIMEOUT_SECONDS,
        socket_timeout=settings.REDIS_SOCKET_TIMEOUT_SECONDS,
        retry=Retry(NoBackoff(), 0),
    )


def create_subscriber() -> AsyncRedis:
    """A client for one pub/sub subscription. Subscribe inside breaker.attempt()."""
    return AsyncRedis.from_url(
        settings.redis_cache_url,
        decode_responses=True,
        socket_connect_timeout=settings.REDIS_SOCKET_TIMEOUT_SECONDS,
        socket_timeout=None,  # events can be hours apart
        health_check_interval=30,
        # Don't reconnect silently: events in between would be lost.
        retry=AsyncRetry(NoBackoff(), 0),
    )


def close_redis() -> None:
    for get_client in (get_redis, get_broker_redis):
        if get_client.cache_info().currsize:  # it was used
            get_client().close()
            get_client.cache_clear()


def log_redis_error(logger: logging.Logger, what: str, exc: Exception) -> None:
    # The breaker logs when the circuit opens. Don't repeat it for each rejected call.
    level = logging.DEBUG if isinstance(exc, CircuitOpenError) else logging.WARNING
    logger.log(level, "%s: %s", what, exc)
