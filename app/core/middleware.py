import logging
import re
import time
import uuid

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.config import settings
from app.core.logging import get_request_id, log_context
from app.core.rate_limit import RateLimitHeadersMiddleware

access_logger = logging.getLogger("app.access")
logger = logging.getLogger(__name__)

# Anything else is replaced, so that nobody can write misleading text into our logs.
VALID_REQUEST_ID = re.compile(r"[A-Za-z0-9._-]{8,64}")

NOT_LOGGED = {"/health", "/health/ready"}  # called every few seconds

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",  # don't guess the content type
    "X-Frame-Options": "DENY",  # don't show our pages inside other websites
    "Referrer-Policy": "no-referrer",  # don't tell other websites our URLs
}


def add_middleware(app: FastAPI) -> None:
    # The last one added is the outermost: it sees the request first.
    app.add_middleware(RateLimitHeadersMiddleware)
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
