from collections.abc import Generator
from typing import Any

import psycopg
from psycopg.errors import _WaitTimeout
from sqlalchemy import URL, Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings

# The worker changes this, see use_worker_timeout().
statement_timeout_ms = settings.DB_STATEMENT_TIMEOUT_MS


# How much longer than statement_timeout to wait, so that normally Postgres is first
GRACE_SECONDS = 2


class AppConnection(psycopg.Connection):
    """Gives up if Postgres doesn't answer.

    It should stop slow queries itself (statement_timeout), but can't if it hangs.
    """

    answer_seconds: float | None = None  # None: wait forever

    def wait(self, gen: Any, *args: Any, **kwargs: Any) -> Any:
        if args or kwargs.get("timeout") is not None:
            return super().wait(gen, *args, **kwargs)
        kwargs["timeout"] = self.answer_seconds
        try:
            return super().wait(gen, **kwargs)
        except _WaitTimeout as exc:
            self.close()  # or a late answer would be taken for that to another query
            raise psycopg.OperationalError("Postgres doesn't answer") from exc


def create_app_engine(url: str | URL) -> Engine:
    engine = create_engine(
        url,
        pool_pre_ping=True,  # replace connections that broke while unused
        pool_size=settings.DB_POOL_SIZE,
        max_overflow=settings.DB_MAX_OVERFLOW,
        pool_timeout=settings.DB_POOL_TIMEOUT_SECONDS,
        pool_recycle=settings.DB_POOL_RECYCLE_SECONDS,
        hide_parameters=True,  # keep values, such as webhook secrets, out of error messages
        connect_args={"connect_timeout": settings.DB_CONNECT_TIMEOUT_SECONDS},
    )

    @event.listens_for(engine, "do_connect")
    def connect(dialect, record, args, params) -> AppConnection:
        params["options"] = f"-c statement_timeout={statement_timeout_ms}"
        connection = AppConnection.connect(*args, **params)
        connection.answer_seconds = statement_timeout_ms / 1000 + GRACE_SECONDS
        return connection

    # pool_pre_ping calls this. If it fails, all the connections in the pool are replaced.
    do_ping = engine.dialect.do_ping

    def ping_quickly(connection: AppConnection) -> bool:
        answer_seconds = connection.answer_seconds
        connection.answer_seconds = settings.DB_PING_TIMEOUT_SECONDS
        try:
            return do_ping(connection)
        finally:
            connection.answer_seconds = answer_seconds

    engine.dialect.do_ping = ping_quickly

    return engine


engine = create_app_engine(settings.DATABASE_URL)
SessionLocal = sessionmaker(bind=engine)


def use_worker_timeout() -> None:
    """Allow slower queries. Nobody is waiting for the worker's."""
    global statement_timeout_ms
    statement_timeout_ms = settings.DB_WORKER_STATEMENT_TIMEOUT_MS
    engine.dispose()  # connections that are open still have the old one


def forget_connections() -> None:
    """For a new child process: connections can't be shared with the parent."""
    engine.dispose(close=False)


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency: one session per request, always closed afterwards."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
