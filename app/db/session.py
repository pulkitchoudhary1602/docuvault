from collections.abc import Generator

from sqlalchemy import URL, Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings

# The worker changes this, see use_worker_timeout().
statement_timeout_ms = settings.DB_STATEMENT_TIMEOUT_MS


def create_app_engine(url: str | URL) -> Engine:
    engine = create_engine(
        url,
        pool_pre_ping=True,  # replace connections that broke while unused
        pool_size=settings.DB_POOL_SIZE,
        max_overflow=settings.DB_MAX_OVERFLOW,
        pool_timeout=settings.DB_POOL_TIMEOUT_SECONDS,
        pool_recycle=settings.DB_POOL_RECYCLE_SECONDS,
        hide_parameters=True,  # keep values, such as webhook secrets, out of error messages
        connect_args={"connect_timeout": 5},
    )

    @event.listens_for(engine, "do_connect")
    def set_statement_timeout(dialect, record, args, params) -> None:
        params["options"] = f"-c statement_timeout={statement_timeout_ms}"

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
