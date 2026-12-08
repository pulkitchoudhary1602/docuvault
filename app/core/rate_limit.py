import hashlib
import hmac
import logging
import threading
import time
from collections.abc import Callable
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from redis import Redis
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api.deps import get_current_user
from app.core import metrics
from app.core.config import settings
from app.core.redis import REDIS_ERRORS, get_redis, log_redis_error
from app.models import User

logger = logging.getLogger(__name__)

RedisClient = Annotated[Redis, Depends(get_redis)]


def current_time() -> float:
    """The limiter's clock. Tests replace this."""
    return time.time()


class LocalCounter:
    """Counts requests in this process's memory, for when Redis is down."""

    MAX_KEYS = 10_000

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.window_start = 0
        self.counts: dict[str, int] = {}

    def count_request(self, key: str, window_start: int) -> int:
        with self._lock:
            # All windows start and end together, so all the old counts expire at once.
            if window_start != self.window_start:
                self.window_start = window_start
                self.counts.clear()
            if key not in self.counts and len(self.counts) >= self.MAX_KEYS:
                del self.counts[next(iter(self.counts))]  # the oldest
            self.counts[key] = self.counts.get(key, 0) + 1
            return self.counts[key]

    def get_count(self, key: str, window_start: int) -> int:
        with self._lock:
            return self.counts.get(key, 0) if window_start == self.window_start else 0

    def reset(self, key: str) -> None:
        with self._lock:
            self.counts.pop(key, None)


local_counter = LocalCounter()
# Separate, because it has a different window.
local_login_counter = LocalCounter()


def rate_limit(
    name: str, limit_setting: str, *, per_user: bool, local_fallback: bool = False
) -> Callable:
    """Make a dependency that allows a number of requests per time window.

    limit_setting is the name of the setting that holds the number. Requests are
    counted per logged-in user if per_user, otherwise per IP address.
    If Redis is down, there is no limit, or with local_fallback, one for each process.
    """

    def limit_by_user(
        request: Request,
        redis: RedisClient,
        user: Annotated[User, Depends(get_current_user)],
    ) -> None:
        check_rate_limit(
            request, redis, name, limit_setting, str(user.id), local_fallback
        )

    def limit_by_ip(request: Request, redis: RedisClient) -> None:
        check_rate_limit(
            request, redis, name, limit_setting, get_client_ip(request), local_fallback
        )

    return limit_by_user if per_user else limit_by_ip


def get_client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def get_window(seconds: int | None = None) -> tuple[int, int, int]:
    """Return the time now, and when the current window starts and ends."""
    now = int(current_time())
    window = seconds or settings.RATE_LIMIT_WINDOW_SECONDS
    window_start = now - now % window
    return now, window_start, window_start + window


def too_many_requests(name: str, now: int, window_end: int) -> HTTPException:
    metrics.inc(metrics.RATE_LIMIT_REJECTIONS, limiter=name)
    return HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail="Too many requests, try again later",
        headers={"Retry-After": str(window_end - now)},
    )


def check_rate_limit(
    request: Request,
    redis: Redis,
    name: str,
    limit_setting: str,
    identifier: str,
    local_fallback: bool,
) -> None:
    """Count this request, and raise 429 if there have been too many."""
    if not settings.RATE_LIMIT_ENABLED:
        return

    limit: int = getattr(settings, limit_setting)
    window = settings.RATE_LIMIT_WINDOW_SECONDS
    now, window_start, window_end = get_window()

    try:
        count = count_request(
            redis, f"ratelimit:{name}:{identifier}:{window_start}", window
        )
    except REDIS_ERRORS as exc:
        log_redis_error(logger, "Rate limiting without Redis", exc)
        if not local_fallback:
            return
        count = local_counter.count_request(f"{name}:{identifier}", window_start)

    # RateLimitHeadersMiddleware adds these to the response.
    request.state.rate_limit_headers = {
        "X-RateLimit-Limit": str(limit),
        "X-RateLimit-Remaining": str(max(limit - count, 0)),
        "X-RateLimit-Reset": str(window_end),
    }
    if count > limit:
        raise too_many_requests(name, now, window_end)


class FailureLimit:
    """Limits failed requests per IP address and window, to stop guessing.

    Call check() first, and count_failure() if the request fails. Both raise 429.
    If Redis is down, each process counts by itself.
    """

    def __init__(self, name: str, limit_setting: str) -> None:
        self.name = name
        self.limit_setting = limit_setting

    @property
    def limit(self) -> int:
        return getattr(settings, self.limit_setting)

    def check(self, request: Request, redis: Redis) -> None:
        if not settings.RATE_LIMIT_ENABLED:
            return
        now, window_start, window_end = get_window()
        key = f"{self.name}:{get_client_ip(request)}"
        try:
            count = int(redis.get(f"ratelimit:{key}:{window_start}") or 0)
        except REDIS_ERRORS as exc:
            log_redis_error(logger, "Rate limiting without Redis", exc)
            count = local_counter.get_count(key, window_start)
        if count >= self.limit:
            raise too_many_requests(self.name, now, window_end)

    def count_failure(self, request: Request, redis: Redis) -> None:
        if not settings.RATE_LIMIT_ENABLED:
            return
        now, window_start, window_end = get_window()
        key = f"{self.name}:{get_client_ip(request)}"
        try:
            count = count_request(
                redis,
                f"ratelimit:{key}:{window_start}",
                settings.RATE_LIMIT_WINDOW_SECONDS,
            )
        except REDIS_ERRORS as exc:
            log_redis_error(logger, "Rate limiting without Redis", exc)
            count = local_counter.count_request(key, window_start)
        # Requests at the same time may all have passed check().
        if count > self.limit:
            raise too_many_requests(self.name, now, window_end)


class LoginFailureLimit:
    """Limits failed logins per account, for attackers with many IP addresses.

    Works the same for emails without an account, or it would reveal which have one.
    Call check() first, then count_failure() or reset(). The first two raise 429.
    If Redis is down, each process counts by itself.
    """

    name = "login_account"

    @staticmethod
    def get_key(email: str) -> str:
        # Hashed with a key, so that Redis doesn't know who tried to log in.
        key = settings.SECRET_KEY.encode()
        message = f"login-account:{email}".encode()
        return f"login_account:{hmac.new(key, message, hashlib.sha256).hexdigest()}"

    def check(self, redis: Redis, email: str) -> None:
        if not settings.RATE_LIMIT_ENABLED:
            return
        now, window_start, window_end = get_window(settings.LOGIN_ACCOUNT_WINDOW_SECONDS)
        key = self.get_key(email)
        try:
            count = int(redis.get(f"ratelimit:{key}:{window_start}") or 0)
        except REDIS_ERRORS as exc:
            log_redis_error(logger, "Rate limiting without Redis", exc)
            count = local_login_counter.get_count(key, window_start)
        if count >= settings.LOGIN_ACCOUNT_MAX_FAILURES:
            raise too_many_requests(self.name, now, window_end)

    def count_failure(self, redis: Redis, email: str) -> None:
        if not settings.RATE_LIMIT_ENABLED:
            return
        window = settings.LOGIN_ACCOUNT_WINDOW_SECONDS
        now, window_start, window_end = get_window(window)
        key = self.get_key(email)
        try:
            count = count_request(redis, f"ratelimit:{key}:{window_start}", window)
        except REDIS_ERRORS as exc:
            log_redis_error(logger, "Rate limiting without Redis", exc)
            count = local_login_counter.count_request(key, window_start)
        # Requests at the same time may all have passed check().
        if count > settings.LOGIN_ACCOUNT_MAX_FAILURES:
            raise too_many_requests(self.name, now, window_end)

    def reset(self, redis: Redis, email: str) -> None:
        _, window_start, _ = get_window(settings.LOGIN_ACCOUNT_WINDOW_SECONDS)
        key = self.get_key(email)
        local_login_counter.reset(key)
        try:
            redis.delete(f"ratelimit:{key}:{window_start}")
        except REDIS_ERRORS as exc:
            log_redis_error(logger, "Rate limiting without Redis", exc)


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
