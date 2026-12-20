import os

# Must run before anything from app is imported. Environment variables win over .env.
os.environ["SECRET_KEY"] = "test-secret-key-that-is-at-least-32-bytes"
os.environ["ALGORITHM"] = "HS256"
os.environ["APP_ENV"] = "development"
os.environ["LOG_LEVEL"] = "INFO"
os.environ["LOG_FORMAT"] = "console"
os.environ["CORS_ORIGINS"] = "https://app.example.com, https://other.example.com"
os.environ["SHUTDOWN_GRACE_SECONDS"] = "10"
os.environ["ACCESS_TOKEN_EXPIRE_MINUTES"] = "30"
os.environ["S3_ACCESS_KEY"] = "test-user"
os.environ["S3_SECRET_KEY"] = "test-password"
os.environ["S3_PUBLIC_ENDPOINT_URL"] = ""
os.environ["REDIS_PASSWORD"] = ""
os.environ.pop("PROMETHEUS_MULTIPROC_DIR", None)
os.environ["MAX_UPLOAD_MB"] = "20"
os.environ["USER_STORAGE_QUOTA_MB"] = "0"
os.environ["REGISTRATION_INVITE_CODE"] = ""
os.environ["MAX_EXTRACTED_PAGES"] = "2000"
os.environ["TXT_PAGE_CHARS"] = "3000"
os.environ["MAX_REQUEST_BODY_BYTES"] = "1048576"
os.environ["EXTRACTION_TIMEOUT_SECONDS"] = "90"
os.environ["DOCX_MAX_ENTRIES"] = "1000"
os.environ["DOCX_MAX_UNCOMPRESSED_BYTES"] = "104857600"
os.environ["DOCX_MAX_PART_BYTES"] = "52428800"
os.environ["DOCX_MAX_COMPRESSION_RATIO"] = "100"
# Most tests use PDFs with very little text. The tests of OCR turn it on.
os.environ["OCR_ENABLED"] = "false"
os.environ["OCR_LANGUAGES"] = "eng"
os.environ["OCR_DPI"] = "200"
os.environ["OCR_MAX_PAGES"] = "30"
os.environ["OCR_PAGE_TIMEOUT_SECONDS"] = "60"
os.environ["OCR_TOTAL_TIMEOUT_SECONDS"] = "240"
os.environ["OCR_MIN_PAGE_CHARS"] = "20"
os.environ["OCR_PREPROCESS"] = "true"
os.environ["OCR_TARGET_DPI"] = "300"
os.environ["OCR_MIN_CONFIDENCE"] = "40"
os.environ["OCR_MAX_ATTEMPTS_PER_PAGE"] = "3"
os.environ["REDIS_SOCKET_TIMEOUT_SECONDS"] = "0.5"
os.environ["REDIS_BREAKER_FAILURE_THRESHOLD"] = "5"
os.environ["REDIS_BREAKER_OPEN_SECONDS"] = "30"
os.environ["SEARCH_CACHE_TTL_SECONDS"] = "60"
os.environ["RATE_LIMIT_ENABLED"] = "true"
os.environ["RATE_LIMIT_WINDOW_SECONDS"] = "60"
os.environ["UPLOAD_RATE_LIMIT"] = "10"
os.environ["SEARCH_RATE_LIMIT"] = "30"
os.environ["AUTH_RATE_LIMIT"] = "10"
os.environ["WEBHOOK_RATE_LIMIT"] = "10"
os.environ["ACTIVITY_RATE_LIMIT"] = "60"
os.environ["PUBLIC_LINK_RATE_LIMIT"] = "60"
os.environ["PUBLIC_LINK_FAILURE_LIMIT"] = "10"
os.environ["WEBHOOK_CONNECT_TIMEOUT_SECONDS"] = "3"
os.environ["WEBHOOK_TIMEOUT_SECONDS"] = "5"
os.environ["WEBHOOK_TOTAL_TIMEOUT_SECONDS"] = "10"
os.environ["WEBHOOK_MAX_ATTEMPTS"] = "6"
os.environ["WEBHOOK_RETRY_DELAYS_SECONDS"] = "[30, 120, 600, 3600, 21600]"
os.environ["WEBHOOK_DISABLE_AFTER_FAILURES"] = "10"
os.environ["WEBHOOK_MAX_ENDPOINTS_PER_USER"] = "5"
os.environ["WEBHOOK_ALLOW_PRIVATE_NETWORKS"] = "false"
os.environ["SWEEPER_INTERVAL_SECONDS"] = "60"
os.environ["SWEEPER_BATCH_SIZE"] = "100"
os.environ["WEBHOOK_PENDING_GRACE_SECONDS"] = "120"
os.environ["WEBHOOK_LEASE_SECONDS"] = "300"
os.environ["DOCUMENT_STUCK_SECONDS"] = "900"
os.environ["DOCUMENT_MAX_REQUEUES"] = "3"
os.environ["DOCUMENT_FAIL_AFTER_SECONDS"] = "3600"
os.environ["METRICS_ENABLED"] = "true"
os.environ["METRICS_TOKEN"] = ""
os.environ["METRICS_WORKER_HOST"] = "127.0.0.1"
os.environ["METRICS_WORKER_PORT"] = "9101"
os.environ["AUDIT_RETENTION_DAYS"] = "365"
os.environ["ENABLE_DOCS"] = ""
os.environ["READINESS_CACHE_SECONDS"] = "0"
os.environ["DB_STATEMENT_TIMEOUT_MS"] = "15000"
os.environ["DB_WORKER_STATEMENT_TIMEOUT_MS"] = "60000"
os.environ["DB_POOL_TIMEOUT_SECONDS"] = "3"
os.environ["DB_CONNECT_TIMEOUT_SECONDS"] = "3"
os.environ["DB_PING_TIMEOUT_SECONDS"] = "2"
os.environ["MAX_CONCURRENT_REQUESTS"] = "30"
os.environ["REQUEST_QUEUE_TIMEOUT_SECONDS"] = "3"
os.environ["CELERY_BROKER_TIMEOUT_SECONDS"] = "2"
os.environ["S3_CONNECT_TIMEOUT_SECONDS"] = "3"
os.environ["S3_READ_TIMEOUT_SECONDS"] = "10"
os.environ["S3_MAX_ATTEMPTS"] = "2"
os.environ["REPROCESS_RATE_LIMIT"] = "10"
os.environ["SHARE_RATE_LIMIT"] = "30"
os.environ["WEBHOOK_SEND_RATE_LIMIT"] = "10"
os.environ["LOGIN_ACCOUNT_MAX_FAILURES"] = "10"
os.environ["LOGIN_ACCOUNT_WINDOW_SECONDS"] = "900"
os.environ["WEBHOOK_DELIVERY_RETENTION_DAYS"] = "30"
os.environ["DOCUMENT_QUEUE_WAIT_SECONDS"] = "1800"

from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fakeredis import FakeRedis, FakeServer
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, make_url, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

import app.models  # noqa: F401  (registers the tables on Base.metadata)
from app.api import health
from app.api import metrics as metrics_api
from app.core import metrics, rate_limit
from app.core import redis as redis_module
from app.core.circuit_breaker import CircuitBreaker
from app.core.config import settings
from app.core.redis import BreakerMixin, get_redis, get_redis_breaker
from app.db.base import Base
from app.db.session import get_db
from app.main import app as fastapi_app
from app.services import state_metrics
from app.services.notifications import InMemoryEventBus, get_event_bus
from app.services.storage import get_storage
from app.tasks.documents import process_document
from app.tasks.webhooks import deliver_webhook
from tests.requirements import skip_or_fail


TEST_DATABASE = "docuvault_test"


class FakeStorage:
    """Stands in for StorageService and keeps files in a dict."""

    def __init__(self):
        self.files = {}
        self.upload_count = 0

    def upload(self, fileobj, key, content_type):
        self.files[key] = fileobj.read()
        self.upload_count += 1

    def download(self, key):
        return self.files[key]

    def ping(self):
        pass

    def delete(self, key):
        self.files.pop(key, None)

    def presigned_download_url(self, key, filename, expires_seconds=300, inline_type=None):
        return f"http://storage.test/{key}" + ("?inline" if inline_type else "")


@pytest.fixture
def storage():
    return FakeStorage()


@pytest.fixture
def db_sessionmaker():
    # StaticPool: share one connection, because each new connection to an
    # in-memory SQLite database would get its own empty database.
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")  # off by default in SQLite

    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine, class_=Session)
    engine.dispose()


@pytest.fixture(scope="session")
def test_database_url():
    """Create the test database if it's missing, and return its URL."""
    # The tests erase this database, so make sure it isn't the real one.
    assert settings.POSTGRES_DB != TEST_DATABASE

    admin_engine = create_engine(
        settings.DATABASE_URL,
        isolation_level="AUTOCOMMIT",  # CREATE DATABASE can't run in a transaction
        connect_args={"connect_timeout": 3},
    )
    try:
        with admin_engine.connect() as connection:
            exists = connection.scalar(
                text("SELECT 1 FROM pg_database WHERE datname = :name"),
                {"name": TEST_DATABASE},
            )
            if not exists:
                connection.execute(text(f"CREATE DATABASE {TEST_DATABASE}"))
    except OperationalError:
        skip_or_fail(
            f"Postgres is not reachable at "
            f"{settings.POSTGRES_HOST}:{settings.POSTGRES_PORT}"
        )
    finally:
        admin_engine.dispose()
    return make_url(settings.DATABASE_URL).set(database=TEST_DATABASE)


@pytest.fixture(scope="session")
def alembic_config(test_database_url):
    config = Config()
    config.set_main_option(
        "script_location", str(Path(__file__).parent.parent / "alembic")
    )
    config.attributes["database_url"] = test_database_url  # read by alembic/env.py
    return config


@pytest.fixture(scope="session")
def postgres_engine(test_database_url, alembic_config):
    """Rebuild the test database from scratch with the migrations."""
    engine = create_engine(test_database_url)
    with engine.begin() as connection:
        connection.execute(text("DROP SCHEMA public CASCADE"))
        connection.execute(text("CREATE SCHEMA public"))
    command.upgrade(alembic_config, "head")
    yield engine
    engine.dispose()


@pytest.fixture
def redis_server():
    """Set redis_server.connected = False to simulate Redis being down."""
    return FakeServer()


class BreakerFakeRedis(BreakerMixin, FakeRedis):
    pass


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture(autouse=True)
def reset_metrics(monkeypatch):
    """Start each test with all metrics at zero."""
    for metric in set(metrics.registry._names_to_collectors.values()):
        if metric._labelnames:
            metric.clear()
        else:
            metric._metric_init()
    monkeypatch.setattr(state_metrics, "status_cache", state_metrics.StatusCache())
    monkeypatch.setattr(health, "readiness_cache", health.ReadinessCache())


@pytest.fixture(autouse=True)
def breaker(monkeypatch, reset_metrics):
    """A new Redis circuit breaker for each test. Its time only moves by breaker.clock.now."""
    real = get_redis_breaker()
    new = CircuitBreaker(
        real.name,
        failure_threshold=real.failure_threshold,
        open_seconds=real.open_seconds,
        failure_types=real.failure_types,
        clock=FakeClock(),
    )
    monkeypatch.setattr(redis_module, "_breaker", new)
    return new


@pytest.fixture(autouse=True)
def local_counter(monkeypatch):
    """The rate limiter's counter for when Redis is down, empty for each test."""
    counter = rate_limit.LocalCounter()
    monkeypatch.setattr(rate_limit, "local_counter", counter)
    monkeypatch.setattr(rate_limit, "local_login_counter", rate_limit.LocalCounter())
    return counter


@pytest.fixture
def redis_client(redis_server):
    return BreakerFakeRedis(server=redis_server, decode_responses=True)


@pytest.fixture
def broker_client(redis_server):
    """The task queue's Redis database."""
    return FakeRedis(server=redis_server, db=1)


@pytest.fixture
def bus():
    return InMemoryEventBus()


@pytest.fixture
def queued(monkeypatch):
    """Replaces the task queue: collects document ids instead of using Redis."""
    document_ids = []
    monkeypatch.setattr(process_document, "delay", document_ids.append)
    return document_ids


@pytest.fixture
def queued_webhooks(monkeypatch):
    """Like queued, for webhook deliveries."""
    delivery_ids = []
    monkeypatch.setattr(deliver_webhook, "delay", delivery_ids.append)
    return delivery_ids


@pytest.fixture
def client(db_sessionmaker, storage, queued, queued_webhooks, redis_client, broker_client, bus):
    def override_get_db():
        db = db_sessionmaker()
        try:
            yield db
        finally:
            db.close()

    fastapi_app.dependency_overrides[get_db] = override_get_db
    fastapi_app.dependency_overrides[get_storage] = lambda: storage
    fastapi_app.dependency_overrides[get_redis] = lambda: redis_client
    fastapi_app.dependency_overrides[health.get_redis_client] = lambda: redis_client
    fastapi_app.dependency_overrides[health.get_storage_factory] = lambda: lambda: storage
    fastapi_app.dependency_overrides[metrics_api.get_session_factory] = (
        lambda: db_sessionmaker
    )
    fastapi_app.dependency_overrides[metrics_api.get_broker] = lambda: broker_client
    fastapi_app.dependency_overrides[get_event_bus] = lambda: bus
    yield TestClient(fastapi_app)
    fastapi_app.dependency_overrides.clear()
