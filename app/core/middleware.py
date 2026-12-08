import logging
import re
import time
import uuid

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core import metrics
from app.core.body_limit import BodyLimitMiddleware
from app.core.config import settings
from app.core.logging import get_request_id, log_context
from app.core.rate_limit import RateLimitHeadersMiddleware

access_logger = logging.getLogger("app.access")
logger = logging.getLogger(__name__)

# Anything else is replaced, so that nobody can write misleading text into our logs.
VALID_REQUEST_ID = re.compile(r"[A-Za-z0-9._-]{8,64}")

NOT_LOGGED = {"/health", "/health/ready", "/metrics"}  # called every few seconds

METRICS_PATH = "/metrics"  # not counted itself

# Clients can send any method and any WebSocket close code. Used as labels, they could
# fill up the memory.
KNOWN_METHODS = {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"}
KNOWN_CLOSE_CODES = {1000, 1001, 1005, 1006, 1011, 1012, 1013, 4400, 4401, 4429}

PUBLIC_LINK_RESULTS = {200: "ok", 404: "not_found", 429: "rate_limited"}

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",  # don't guess the content type
    "X-Frame-Options": "DENY",  # don't show our pages inside other websites
    "Referrer-Policy": "no-referrer",  # don't tell other websites our URLs
}


def add_middleware(app: FastAPI) -> None:
    # The last one added is the outermost: it sees the request first.
    app.add_middleware(RateLimitHeadersMiddleware)
    app.add_middleware(BodyLimitMiddleware)
    app.add_middleware(UnhandledErrorMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.CORS_ORIGINS,
        # Credentials here means cookies, which we don't use.
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
        expose_headers=[
            "X-Request-ID",
            "X-Cache",
            "X-RateLimit-Limit",
            "X-RateLimit-Remaining",
            "X-RateLimit-Reset",
            "Retry-After",
        ],
    )
    app.add_middleware(RequestMiddleware)
    app.add_middleware(MetricsMiddleware)


class MetricsMiddleware:
    """Counts and times the requests, and counts how WebSockets end."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["path"] != METRICS_PATH:
            await self.handle_http(scope, receive, send)
        elif scope["type"] == "websocket":
            await self.handle_websocket(scope, receive, send)
        else:
            await self.app(scope, receive, send)

    async def handle_http(self, scope: Scope, receive: Receive, send: Send) -> None:
        status_code = 500

        async def watch_send(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
            await send(message)

        metrics.inc(metrics.HTTP_IN_PROGRESS)
        start = time.perf_counter()
        try:
            await self.app(scope, receive, watch_send)
        finally:
            metrics.inc(metrics.HTTP_IN_PROGRESS, -1)
            measure_request(scope, status_code, time.perf_counter() - start)

    async def handle_websocket(
        self, scope: Scope, receive: Receive, send: Send
    ) -> None:
        accepted = False
        code: int | None = None  # of whichever side closes first

        async def watch_receive() -> Message:
            nonlocal code
            message = await receive()
            if message["type"] == "websocket.disconnect" and code is None:
                code = message.get("code", 1005)
            return message

        async def watch_send(message: Message) -> None:
            nonlocal accepted, code
            if message["type"] == "websocket.accept":
                accepted = True
            elif message["type"] == "websocket.close" and code is None:
                code = message.get("code", 1000)
            await send(message)

        try:
            await self.app(scope, watch_receive, watch_send)
        finally:
            if accepted:
                code = code or 1006  # it just broke off
                label = code if code in KNOWN_CLOSE_CODES else "other"
                metrics.inc(metrics.WEBSOCKET_CLOSES, code=label)


def measure_request(scope: Scope, status_code: int, seconds: float) -> None:
    # The template, like /public/links/{token}. The real path may contain secrets.
    route = getattr(scope.get("route"), "path", "unmatched")
    method = scope["method"] if scope["method"] in KNOWN_METHODS else "other"
    metrics.inc(metrics.HTTP_REQUESTS, method=method, route=route, status=status_code)
    metrics.observe(metrics.HTTP_DURATION, seconds, method=method, route=route)
    if route.startswith("/public/links/") and status_code in PUBLIC_LINK_RESULTS:
        metrics.inc(
            metrics.PUBLIC_LINK_REQUESTS, result=PUBLIC_LINK_RESULTS[status_code]
        )


class RequestMiddleware:
    """Request ids, the access log and security headers."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        request_id = Headers(scope=scope).get("X-Request-ID", "")
        if not VALID_REQUEST_ID.fullmatch(request_id):
            request_id = str(uuid.uuid4())

        with log_context(request_id):
            if scope["type"] == "http":
                await self.handle_http(scope, receive, send, request_id)
            else:
                await self.app(scope, receive, send)

    async def handle_http(
        self, scope: Scope, receive: Receive, send: Send, request_id: str
    ) -> None:
        status_code = 500

        async def send_with_headers(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
                headers = MutableHeaders(scope=message)
                headers["X-Request-ID"] = request_id
                headers.update(SECURITY_HEADERS)
                # For all answers, because a link can be enabled and disabled any time.
                if scope["path"].startswith("/public/"):
                    headers["Cache-Control"] = "no-store"
            await send(message)

        start = time.perf_counter()
        try:
            await self.app(scope, receive, send_with_headers)
        finally:
            duration_ms = round((time.perf_counter() - start) * 1000, 1)
            log_access(scope, status_code, duration_ms)


def log_access(scope: Scope, status_code: int, duration_ms: float) -> None:
    # The template, like /documents/{document_id}. Set by FastAPI if there's a match.
    route = getattr(scope.get("route"), "path", "(no route)")
    if route in NOT_LOGGED:
        return
    method = scope["method"]
    access_logger.info(
        "%s %s %s",
        method,
        route,
        status_code,
        extra={
            "method": method,
            "route": route,
            "status_code": status_code,
            "duration_ms": duration_ms,
        },
    )


class UnhandledErrorMiddleware:
    """Logs errors that nothing else handled, and hides the details from the client."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        response_started = False

        async def watch_send(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, receive, watch_send)
        except Exception:
            logger.exception("Unhandled error")
            if response_started:
                raise  # too late for another response
            response = JSONResponse(
                {"detail": "Internal server error", "request_id": get_request_id()},
                status_code=500,
            )
            await response(scope, receive, send)
