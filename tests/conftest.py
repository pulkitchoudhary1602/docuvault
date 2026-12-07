import os

# Must run before anything from app is imported. Environment variables win over .env.
os.environ["SECRET_KEY"] = "test-secret-key-that-is-at-least-32-bytes"
os.environ["ALGORITHM"] = "HS256"
os.environ["ACCESS_TOKEN_EXPIRE_MINUTES"] = "30"
os.environ["S3_ACCESS_KEY"] = "test-user"
os.environ["S3_SECRET_KEY"] = "test-password"
os.environ["MAX_UPLOAD_MB"] = "20"

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

import app.models  # noqa: F401  (registers the tables on Base.metadata)
from app.db.base import Base
from app.db.session import get_db
from app.main import app as fastapi_app
from app.services.storage import get_storage


class FakeStorage:
    """Stands in for StorageService and keeps files in a dict."""

    def __init__(self):
        self.files = {}
        self.upload_count = 0

    def upload(self, fileobj, key, content_type):
        self.files[key] = fileobj.read()
        self.upload_count += 1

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
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine, class_=Session)
    engine.dispose()


@pytest.fixture
def client(db_sessionmaker, storage):
    def override_get_db():
        db = db_sessionmaker()
        try:
            yield db
        finally:
            db.close()

    fastapi_app.dependency_overrides[get_db] = override_get_db
    fastapi_app.dependency_overrides[get_storage] = lambda: storage
    yield TestClient(fastapi_app)
    fastapi_app.dependency_overrides.clear()
