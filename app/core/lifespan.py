"""What happens when the API starts and stops."""

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.core.config import settings, validate_production_settings
from app.core.logging import configure_logging
from app.core.redis import close_redis
from app.db.session import engine
from app.services.connections import manager

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    configure_logging()
    validate_production_settings(settings)
    app.state.shutting_down = False
    logger.info("Started", extra={"app_env": settings.APP_ENV})
    yield
    await shut_down(app)


async def shut_down(app: FastAPI) -> None:
    logger.info("Shutdown: started")
    app.state.shutting_down = True  # makes /health/ready return 503
    try:
        async with asyncio.timeout(settings.SHUTDOWN_GRACE_SECONDS):
            await run_step("close WebSockets", manager.close_all())
            await run_step("close Redis", asyncio.to_thread(close_redis))
            await run_step("close database", asyncio.to_thread(engine.dispose))
    except TimeoutError:
        logger.warning("Shutdown: took too long, skipping the rest")
    logger.info("Shutdown: finished")


async def run_step(name: str, step: Awaitable[None]) -> None:
    try:
        await step
    except Exception:
        logger.exception("Shutdown: %s failed", name)  # continue with the next step
    else:
        logger.info("Shutdown: %s done", name)
