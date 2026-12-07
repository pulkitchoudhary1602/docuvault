import logging
import time
from collections.abc import Callable
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from redis import Redis
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api.deps import get_current_user
from app.core.config import settings
from app.core.redis import REDIS_ERRORS, get_redis
from app.models import User

logger = logging.getLogger(__name__)

RedisClient = Annotated[Redis, Depends(get_redis)]


def current_time() -> float:
    """The limiter's clock. Tests replace this."""
    return time.time()


def rate_limit(name: str, limit_setting: str, *, per_user: bool) -> Callable:
    """Make a dependency that allows a number of requests per time window.

    limit_setting is the name of the setting that holds the number. Requests are
    counted per logged-in user if per_user, otherwise per IP address.
    """

    def limit_by_user(
        request: Request,
        redis: RedisClient,
        user: Annotated[User, Depends(get_current_user)],
    ) -> None:
        check_rate_limit(request, redis, name, limit_setting, str(user.id))

    def limit_by_ip(request: Request, redis: RedisClient) -> None:
        ip = request.client.host if request.client else "unknown"
        check_rate_limit(request, redis, name, limit_setting, ip)

    return limit_by_user if per_user else limit_by_ip


def check_rate_limit(
    request: Request, redis: Redis, name: str, limit_setting: str, identifier: str
) -> None:
    """Count this request, and raise 429 if there have been too many."""
    if not settings.RATE_LIMIT_ENABLED:
        return

    limit: int = getattr(settings, limit_setting)
    window = settings.RATE_LIMIT_WINDOW_SECONDS
    now = int(current_time())
    window_start = now - now % window
    window_end = window_start + window

    try:
        count = count_request(
            redis, f"ratelimit:{name}:{identifier}:{window_start}", window
        )
    except REDIS_ERRORS as exc:
        logger.warning("Rate limiting skipped, Redis error: %s", exc)
        return

    # RateLimitHeadersMiddleware adds these to the response.
    request.state.rate_limit_headers = {
        "X-RateLimit-Limit": str(limit),
        "X-RateLimit-Remaining": str(max(limit - count, 0)),
        "X-RateLimit-Reset": str(window_end),
    }
    if count > limit:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many requests, try again later",
            headers={"Retry-After": str(window_end - now)},
        )


def count_request(redis: Redis, key: str, expire_seconds: int) -> int:
    # A transaction runs both commands or neither, so no key is left without expiry.
    with redis.pipeline(transaction=True) as pipeline:
        pipeline.incr(key)
        pipeline.expire(key, expire_seconds)
        count, _ = pipeline.execute()
    return count


class RateLimitHeadersMiddleware:
    """Adds the X-RateLimit headers to every response, including errors.

    A dependency can't do this, because FastAPI drops its headers on errors.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        state = scope.setdefault("state", {})  # this is what request.state uses

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message).update(
                    state.get("rate_limit_headers", {})
                )
            await send(message)

        await self.app(scope, receive, send_with_headers)
