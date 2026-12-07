from functools import lru_cache

from redis import Redis
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from redis.retry import Retry

from app.core.config import settings

# What to catch when Redis is unreachable.
REDIS_ERRORS = (RedisError, OSError)


@lru_cache
def get_redis() -> Redis:
    """FastAPI dependency: one shared client. It connects on first use."""
    return Redis.from_url(
        settings.REDIS_CACHE_URL,
        decode_responses=True,
        # Give up quickly: the app works without Redis, so don't keep users waiting.
        socket_connect_timeout=1,
        socket_timeout=1,
        retry=Retry(NoBackoff(), 0),
    )


def close_redis() -> None:
    if get_redis.cache_info().currsize:  # it was used
        get_redis().close()
        get_redis.cache_clear()
