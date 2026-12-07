"""Search tests. They need a real Postgres, and use their own database on it."""

import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, make_url, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from app.core.config import settings
from app.models import Document, DocumentPage, User
from app.services.search import search_documents

pytestmark = pytest.mark.postgres

TEST_DATABASE = "docuvault_test"
BEFORE_SEARCH = "e88a9d40661a"  # the migration before the search one
PASSWORD = "correct-password"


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
        pytest.skip(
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


# Replaces the SQLite fixture in conftest.py, so `client` uses Postgres in this file.
@pytest.fixture
def db_sessionmaker(postgres_engine):
    with postgres_engine.begin() as connection:
        connection.execute(text("TRUNCATE users CASCADE"))
    return sessionmaker(bind=postgres_engine)


def auth_headers(client, email):
    client.post("/auth/register", json={"email": email, "password": PASSWORD})
    response = client.post("/auth/login", data={"username": email, "password": PASSWORD})
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


@pytest.fixture
def alice(client):
    return auth_headers(client, "alice@example.com")


@pytest.fixture
def add_document(db_sessionmaker, alice):
    """Add a document owned by Alice, with one page per text."""

    def add(filename, *page_texts, status="ready", day=1):
        document_id = uuid.uuid4()
        with db_sessionmaker.begin() as db:
            db.add(
                Document(
                    id=document_id,
                    owner=db.scalar(
                        select(User).where(User.email == "alice@example.com")
                    ),
                    filename=filename,
                    content_type="text/plain",
                    size_bytes=1,
                    storage_key=str(document_id),
                    status=status,
                    created_at=datetime(2026, 1, day, tzinfo=timezone.utc),
                    pages=[
                        DocumentPage(page_number=number, content=content)
                        for number, content in enumerate(page_texts, start=1)
                    ],
                )
            )
        return str(document_id)

    return add


@pytest.fixture
def search(client, alice):
    def run(q, headers=alice, **params):
        response = client.get("/search", headers=headers, params={"q": q, **params})
        assert response.status_code == 200, response.text
        return response.json()

    return run


def filenames(body):
    return [result["filename"] for result in body["results"]]


def test_word_in_two_of_three_documents(add_document, search):
    add_document("once.txt", "The contract was signed in spring.", day=2)
    twice_id = add_document("twice.txt", "One contract replaces another contract.")
    add_document("other.txt", "Nothing relevant here.")

    body = search("  contract ")

    assert filenames(body) == ["twice.txt", "once.txt"]  # best match first
    assert body["query"] == "contract"
    assert (body["total"], body["limit"], body["offset"]) == (2, 10, 0)
    best, second = body["results"]
    assert best["document_id"] == twice_id
    assert best["content_type"] == "text/plain"
    assert best["best_score"] > second["best_score"] > 0
    assert best["hits"][0]["score"] == best["best_score"]
    assert "<mark>contract</mark>" in second["hits"][0]["snippet"]


def test_word_forms_match(add_document, search):
    add_document("a.txt", "They were running quickly.")

    assert filenames(search("run")) == ["a.txt"]


def test_equal_scores_are_newest_first(add_document, search):
    add_document("old.txt", "apple", day=1)
    add_document("new.txt", "apple", day=2)

    assert filenames(search("apple")) == ["new.txt", "old.txt"]


def test_several_matching_pages(add_document, search):
    add_document(
        "a.txt", "apple", "banana", "apple apple apple", "apple", "apple apple", "apple"
    )

    body = search("apple")

    assert body["total"] == 1
    [result] = body["results"]
    assert result["match_count"] == 5
    assert [hit["page_number"] for hit in result["hits"]] == [3, 5, 1]


def test_quoted_phrase(add_document, search):
    add_document("exact.txt", "The annual report is ready.")
    add_document("apart.txt", "The report about annual sales.")

    assert filenames(search('"annual report"')) == ["exact.txt"]
    assert search("annual report")["total"] == 2


def test_or(add_document, search):
    add_document("a.txt", "apple")
    add_document("b.txt", "banana")
    add_document("c.txt", "cherry")

    assert set(filenames(search("apple OR banana"))) == {"a.txt", "b.txt"}


def test_excluded_word(add_document, search):
    add_document("fruit.txt", "apple and banana")
    add_document("apple.txt", "apple and cherry")

    assert filenames(search("apple -banana")) == ["apple.txt"]


def test_other_user_sees_nothing(client, add_document, search):
    add_document("a.txt", "apple")
    bob = auth_headers(client, "bob@example.com")

    body = search("apple", headers=bob)

    assert (body["total"], body["results"]) == (0, [])


def test_shared_document(client, alice, add_document, search):
    document_id = add_document("shared.txt", "apple")
    add_document("private.txt", "apple")
    processing_id = add_document("processing.txt", "apple", status="processing")
    bob = auth_headers(client, "bob@example.com")
    carol = auth_headers(client, "carol@example.com")
    bob_id = client.get("/auth/me", headers=bob).json()["id"]

    def share(shared_id, email, permission):
        response = client.post(
            f"/documents/{shared_id}/shares",
            headers=alice,
            json={"email": email, "permission": permission},
        )
        assert response.status_code == 201

    assert search("apple", headers=bob)["total"] == 0

    share(document_id, "bob@example.com", "view")
    share(document_id, "carol@example.com", "edit")
    share(processing_id, "bob@example.com", "view")

    for headers, access in ((bob, "view"), (carol, "edit")):
        body = search("apple", headers=headers)
        assert body["total"] == 1
        [result] = body["results"]
        assert (result["filename"], result["access"]) == ("shared.txt", access)
        assert result["match_count"] == 1
    # Alice sees each document once, however many people it's shared with.
    results = search("apple")["results"]
    assert sorted(r["filename"] for r in results) == ["private.txt", "shared.txt"]
    assert {r["access"] for r in results} == {"owner"}

    client.delete(f"/documents/{document_id}/shares/{bob_id}", headers=alice)

    assert search("apple", headers=bob)["total"] == 0
    assert search("apple", headers=carol)["total"] == 1


@pytest.mark.parametrize("status", ["processing", "failed"])
def test_only_ready_documents(add_document, search, status):
    add_document("a.txt", "apple", status=status)

    assert search("apple")["total"] == 0


def test_pagination(add_document, search):
    for day in (1, 2, 3):
        add_document(f"{day}.txt", "apple", "apple", day=day)

    first = search("apple", limit=2)
    second = search("apple", limit=2, offset=2)
    beyond = search("apple", limit=2, offset=10)

    assert filenames(first) == ["3.txt", "2.txt"]
    assert filenames(second) == ["1.txt"]
    assert filenames(beyond) == []
    assert first["total"] == second["total"] == beyond["total"] == 3


@pytest.mark.parametrize(
    "q", ["!!", "...???", "the and of", '""', "--", "':*&|", "\x00\x00"]
)
def test_query_without_words(add_document, search, q):
    add_document("a.txt", "the apple and the banana of ...")

    body = search(q)

    assert (body["total"], body["results"]) == (0, [])


def test_empty_query(add_document, db_sessionmaker):
    add_document("a.txt", "apple")

    with db_sessionmaker() as db:
        user = db.scalar(select(User))
        assert search_documents(db, user, "", limit=10, offset=0) == ([], 0)


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"q": "a"},
        {"q": " a "},
        {"q": "x" * 201},
        {"q": "apple", "limit": 51},
        {"q": "apple", "offset": -1},
    ],
)
def test_invalid_params(client, alice, params):
    assert client.get("/search", headers=alice, params=params).status_code == 422


def test_without_token(client):
    assert client.get("/search", params={"q": "apple"}).status_code == 401


def test_html_is_escaped(add_document, search):
    add_document(
        "a.txt",
        "apple 5 < 6 & 7 <script>alert(1)</script> <mark>pie</mark> "
        "<img src=x onerror=alert(1) <b",
    )

    [result] = search("apple")["results"]
    snippet = result["hits"][0]["snippet"]

    assert "<mark>apple</mark> 5 &lt; 6 &amp; 7" in snippet
    without_marks = snippet.replace("<mark>apple</mark>", "")
    assert "<" not in without_marks and ">" not in without_marks


def test_autogenerate_finds_no_differences(postgres_engine, alembic_config):
    command.check(alembic_config)  # raises if the models and migrations differ


def test_search_migration_can_be_undone(postgres_engine, alembic_config):
    def has_search_column():
        columns = inspect(postgres_engine).get_columns("document_pages")
        return "search_vector" in [column["name"] for column in columns]

    assert has_search_column()
    command.downgrade(alembic_config, BEFORE_SEARCH)
    try:
        assert not has_search_column()
    finally:
        command.upgrade(alembic_config, "head")
    assert has_search_column()
