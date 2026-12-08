"""Turns errors into responses."""

import logging

from boto3.exceptions import Boto3Error
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

logger = logging.getLogger(__name__)

STORAGE_ERRORS = (BotoCoreError, ClientError, Boto3Error)


def add_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(RequestValidationError, handle_validation_error)
    for error in STORAGE_ERRORS:
        app.add_exception_handler(error, handle_storage_error)


async def handle_validation_error(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    """Like FastAPI's own, but without the values, which may be passwords."""
    detail = [
        {
            "type": error["type"],
            "loc": [clean(part) for part in error["loc"]],
            "msg": clean(get_message(error)),
        }
        for error in exc.errors()
    ]
    return JSONResponse(
        {"detail": detail}, status_code=status.HTTP_422_UNPROCESSABLE_CONTENT
    )


def get_message(error: dict) -> str:
    message = error["msg"]
    if "reason" in error.get("ctx", {}):  # for emails, it can quote parts of the value
        message = message.split(":")[0]
    return message


def clean(part: str | int) -> str | int:
    # Broken Unicode couldn't be sent.
    return part.encode(errors="replace").decode() if isinstance(part, str) else part


async def handle_storage_error(request: Request, exc: Exception) -> JSONResponse:
    logger.error("Storage failed: %s", type(exc).__name__, exc_info=exc)
    return JSONResponse(
        {"detail": "File storage is unavailable, try again later"},
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
    )
