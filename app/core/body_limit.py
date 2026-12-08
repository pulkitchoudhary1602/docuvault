from fastapi import HTTPException, status
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.config import settings

# An upload also contains the filename and separators.
MULTIPART_OVERHEAD = 64 * 1024


def get_limit(scope: Scope) -> tuple[int, str]:
    """Return the maximum size in bytes, and the error message for larger bodies."""
    if scope["method"] == "POST" and scope["path"] == "/documents":
        limit = settings.MAX_UPLOAD_MB * 1024 * 1024 + MULTIPART_OVERHEAD
        return limit, f"File is larger than {settings.MAX_UPLOAD_MB} MB"
    limit = settings.MAX_REQUEST_BODY_BYTES
    return limit, f"Request body is larger than {limit} bytes"


class BodyLimitMiddleware:
    """Answers requests that are too large with 413.

    FastAPI reads the whole body before it checks the login or rate limits, so without this,
    anyone could fill up the memory or the disk.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        limit, message = get_limit(scope)
        content_length = Headers(scope=scope).get("Content-Length", "")
        if content_length.isdecimal() and int(content_length[:20]) > limit:
            response = JSONResponse(
                {"detail": message}, status_code=status.HTTP_413_CONTENT_TOO_LARGE
            )
            await response(scope, receive, send)
            return

        # Also count, because Content-Length may be missing or wrong.
        size = 0

        async def limited_receive() -> Message:
            nonlocal size
            event = await receive()
            size += len(event.get("body", b""))
            if size > limit:
                # FastAPI turns this into the response.
                raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, message)
            return event

        await self.app(scope, limited_receive, send)
