import asyncio
import json
import logging
import uuid
from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect, status
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.orm import Session
from starlette.websockets import WebSocketState

from app.core.circuit_breaker import CircuitOpenError
from app.core.logging import set_user_id
from app.core.security import InvalidAccessTokenError, decode_access_token
from app.db.session import get_db
from app.models import User
from app.services.connections import manager
from app.services.notifications import EventBus, get_event_bus

logger = logging.getLogger(__name__)

router = APIRouter()

AUTH_TIMEOUT_SECONDS = 5

# 4000-4999 are for an app's own close codes. These resemble HTTP status codes.
INVALID_MESSAGE = 4400
UNAUTHORIZED = 4401
TOO_MANY_CONNECTIONS = 4429


class InvalidMessageError(Exception):
    """The client sent something that isn't a JSON object."""


class AuthenticationError(Exception):
    """The client didn't send a valid token in time."""


@router.websocket("/ws/notifications")
async def notifications(
    websocket: WebSocket,
    db: Annotated[Session, Depends(get_db)],
    bus: Annotated[EventBus, Depends(get_event_bus)],
) -> None:
    await websocket.accept()
    try:
        user_id = await authenticate(websocket, db)
    except WebSocketDisconnect:
        return
    except AuthenticationError:
        await close(websocket, UNAUTHORIZED, "Authentication failed")
        return

    set_user_id(user_id)
    if not manager.add(user_id, websocket):
        await close(websocket, TOO_MANY_CONNECTIONS, "Too many connections")
        return
    try:
        # Leaving this block unsubscribes.
        async with bus.subscribe(user_id) as messages:
            await websocket.send_json({"type": "ready", "user_id": str(user_id)})
            await run_until_first_ends(
                forward_events(websocket, messages), answer_client(websocket)
            )
    except WebSocketDisconnect:
        pass
    except InvalidMessageError:
        await close(websocket, INVALID_MESSAGE, "Invalid message")
    except CircuitOpenError:  # from subscribe(): Redis is down
        await close(websocket, status.WS_1013_TRY_AGAIN_LATER, "Try again later")
    except Exception:
        # If we closed the connection ourselves (close_all), errors are expected.
        if websocket.application_state != WebSocketState.DISCONNECTED:
            logger.exception("Notifications for user %s failed", user_id)
            await close(websocket, status.WS_1011_INTERNAL_ERROR, "Internal error")
    finally:
        manager.remove(user_id, websocket)


async def authenticate(websocket: WebSocket, db: Session) -> uuid.UUID:
    """Wait for the auth message, and return the user's id."""
    try:
        async with asyncio.timeout(AUTH_TIMEOUT_SECONDS):
            message = await receive_message(websocket)
        token = message.get("token")
        if message.get("type") != "auth" or not isinstance(token, str):
            raise AuthenticationError
        user_id = decode_access_token(token)
    except (TimeoutError, InvalidMessageError, InvalidAccessTokenError) as exc:
        raise AuthenticationError from exc

    if not await run_in_threadpool(user_exists, db, user_id):
        raise AuthenticationError
    return user_id


def user_exists(db: Session, user_id: uuid.UUID) -> bool:
    try:
        return db.get(User, user_id) is not None
    finally:
        # get_db only closes the session when the WebSocket ends. Close it now, or
        # each WebSocket would occupy a database connection the whole time.
        db.close()


async def receive_message(websocket: WebSocket) -> dict[str, Any]:
    message = await websocket.receive()
    if message["type"] == "websocket.disconnect":
        raise WebSocketDisconnect(message.get("code", 1000))
    try:
        data = json.loads(message.get("text") or "")
    except (ValueError, RecursionError) as exc:
        raise InvalidMessageError from exc
    if not isinstance(data, dict):
        raise InvalidMessageError
    return data


async def forward_events(websocket: WebSocket, messages: AsyncIterator[str]) -> None:
    async for message in messages:
        await websocket.send_text(message)


async def answer_client(websocket: WebSocket) -> None:
    while True:
        message = await receive_message(websocket)
        if message.get("type") == "ping":
            await websocket.send_json({"type": "pong"})


async def run_until_first_ends(*coroutines) -> None:
    """Run all at the same time. When one ends or fails, stop the others."""
    tasks = [asyncio.create_task(coroutine) for coroutine in coroutines]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.wait(tasks)
    for task in done:
        task.result()  # raises the task's exception, if it failed


async def close(websocket: WebSocket, code: int, reason: str) -> None:
    try:
        await websocket.close(code, reason)
    except (RuntimeError, WebSocketDisconnect):
        pass  # already closed
