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
os.environ["MAX_UPLOAD_MB"] = "20"
os.environ["MAX_EXTRACTED_PAGES"] = "2000"
os.environ["TXT_PAGE_CHARS"] = "3000"
os.environ["SEARCH_CACHE_TTL_SECONDS"] = "60"
os.environ["RATE_LIMIT_ENABLED"] = "true"
os.environ["RATE_LIMIT_WINDOW_SECONDS"] = "60"
os.environ["UPLOAD_RATE_LIMIT"] = "10"
os.environ["SEARCH_RATE_LIMIT"] = "30"
os.environ["AUTH_RATE_LIMIT"] = "10"
os.environ["WEBHOOK_RATE_LIMIT"] = "10"
os.environ["WEBHOOK_TIMEOUT_SECONDS"] = "5"
os.environ["WEBHOOK_MAX_ATTEMPTS"] = "6"
os.environ["WEBHOOK_RETRY_DELAYS_SECONDS"] = "[30, 120, 600, 3600, 21600]"
os.environ["WEBHOOK_DISABLE_AFTER_FAILURES"] = "10"
os.environ["WEBHOOK_MAX_ENDPOINTS_PER_USER"] = "5"
os.environ["WEBHOOK_ALLOW_PRIVATE_NETWORKS"] = "false"

import pytest
from fakeredis import FakeRedis, FakeServer
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

import app.models  # noqa: F401  (registers the tables on Base.metadata)
from app.core.redis import get_redis
from app.db.base import Base
from app.db.session import get_db
from app.main import app as fastapi_app
from app.services.notifications import InMemoryEventBus, get_event_bus
from app.services.storage import get_storage
from app.tasks.documents import process_document
from app.tasks.webhooks import deliver_webhook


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

    def presigned_download_url(self, key, filename, expires_seconds=300):
        return f"http://storage.test/{key}"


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


@pytest.fixture
def redis_server():
    """Set redis_server.connected = False to simulate Redis being down."""
    return FakeServer()


@pytest.fixture
def redis_client(redis_server):
    return FakeRedis(server=redis_server, decode_responses=True)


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
def client(db_sessionmaker, storage, queued, queued_webhooks, redis_client, bus):
    def override_get_db():
        db = db_sessionmaker()
        try:
            yield db
        finally:
            db.close()

    fastapi_app.dependency_overrides[get_db] = override_get_db
    fastapi_app.dependency_overrides[get_storage] = lambda: storage
    fastapi_app.dependency_overrides[get_redis] = lambda: redis_client
    fastapi_app.dependency_overrides[get_event_bus] = lambda: bus
    yield TestClient(fastapi_app)
    fastapi_app.dependency_overrides.clear()
