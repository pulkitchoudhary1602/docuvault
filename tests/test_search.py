"""Search tests. They need a real Postgres, and use their own database on it."""

import uuid
from datetime import datetime, timezone

import pytest
from alembic import command
from sqlalchemy import inspect, select, text
from sqlalchemy.orm import sessionmaker

from app.models import Document, DocumentPage, User
from app.services.search import search_documents, split_last_word

pytestmark = pytest.mark.postgres

BEFORE_SEARCH = "e88a9d40661a"  # the migration before the search one
PASSWORD = "correct-password"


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
    "q", ["!!", "...???", "the and of", '""', "--", "':*&|"]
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


# --- The last word as a prefix ---


def snippets(body):
    return [hit["snippet"] for result in body["results"] for hit in result["hits"]]


@pytest.mark.parametrize(
    ("q", "expected"),
    [
        ("pyth", ("", "pyth")),
        ("Backend  Pyth", ("Backend", "pyth")),
        ("apple OR pyth", ("apple OR", "pyth")),
        ('"a b" pyth', ('"a b"', "pyth")),
        ("py:*", ("", "py")),
        ("a p", None),
        ("a OR", None),
        ("a or", None),
        ("a -pyth", None),
        ('"pyth"', None),
        ('"annual pyth', None),
        ('"annual pyth"', None),
        ("a&b", None),
        ("c_d", None),
        ("'", None),
        ("", None),
    ],
)
def test_split_last_word(q, expected):
    assert split_last_word(q) == expected


@pytest.mark.parametrize("q", ["py", "pyth", "PYTH", "python", "python pyth", "the pyth"])
def test_prefix(add_document, search, q):
    add_document("a.txt", "We use Python daily.")
    add_document("b.txt", "We use Java daily.")

    body = search(q)

    assert filenames(body) == ["a.txt"]
    assert "<mark>Python</mark>" in snippets(body)[0]


@pytest.mark.parametrize("q", ["engin", "engineer", "engineering"])
def test_prefix_of_stemmed_word(add_document, search, q):
    add_document("a.txt", "Software engineering.")

    assert "<mark>engineering</mark>" in snippets(search(q))[0]


@pytest.mark.parametrize(
    "q", ["use p", '"pyth"', '"use pyth"', '"use pyth', "pyth use", "xyth", "ython"]
)
def test_not_a_prefix(add_document, search, q):
    add_document("a.txt", "We use Python daily.")

    assert search(q)["total"] == 0


def test_prefix_with_other_words(add_document, search):
    add_document("both.txt", "backend Python")
    add_document("one.txt", "Python")
    add_document("other.txt", "backend Java")
    add_document("draft.txt", "backend Python secret")

    def found(q):
        return set(filenames(search(q)))

    assert found("backend pyth") == {"both.txt", "draft.txt"}
    assert found("-secret backend pyth") == {"both.txt"}
    assert found("-backend pyth") == {"one.txt"}
    assert found("python -secr") == {"both.txt", "one.txt", "draft.txt"}
    assert found("python -secret") == {"both.txt", "one.txt"}
    assert found("java OR pyth") == {"both.txt", "one.txt", "other.txt", "draft.txt"}
    assert found('"backend python" secr') == {"draft.txt"}


@pytest.mark.parametrize(
    "q",
    [
        "py:*", "a&b", "x '", "''", "pyth'", "x | !", "pyth\\", "x <-> yy", "(pyth", "x:A*",
        "日本", "²²", "é́é́", "x 1e5", "x -5.5", "x%", "docuvaultlastword",
    ],
)
def test_special_characters_in_last_word(add_document, search, q):
    add_document("doc.txt", "apple")

    assert search(q, scope="content")["total"] == 0


def test_whole_words_rank_above_prefixes(add_document, search):
    add_document("whole.txt", "cat", day=1)
    add_document("prefix.txt", "catalog " * 50, day=2)
    add_document("two.txt", "catalog " * 50, "cat", day=3)

    body = search("cat")

    assert filenames(body) == ["two.txt", "whole.txt", "prefix.txt"]
    assert [hit["page_number"] for hit in body["results"][0]["hits"]] == [2, 1]


def test_prefix_does_not_affect_names(add_document, search):
    add_document("doc.txt", "Python")

    assert search("pyth", scope="name")["total"] == 0
    assert search("pyth", scope="content")["total"] == 1


# --- Filenames ---


@pytest.mark.parametrize(
    "q",
    [
        "mark",
        "MARK",
        "sem mark",
        "mark sem",
        "sem OR mark",
        '"of term"',
        "sem -draft",
        '-"term of" mark',
    ],
)
def test_name_matches(add_document, search, q):
    add_document("Sem-Marksheet of Term.pdf", "apple")

    [result] = search(q)["results"]

    assert result["matched_in"] == ["name"]
    assert (result["hits"], result["match_count"], result["best_score"]) == ([], 0, 0)
    assert result["status"] == "ready"


@pytest.mark.parametrize(
    "q", ["sem physics", '"term of"', "mark -sem", "-physics", 'mark -"of term"', "%%", "__"]
)
def test_name_does_not_match(add_document, search, q):
    add_document("Sem-Marksheet of Term.pdf")

    assert search(q)["total"] == 0


@pytest.mark.parametrize(
    ("q", "expected"),
    [
        ("100%", ["100% done.txt"]),
        ("a_b", ["a_b.txt"]),
        (r"c\d", [r"c\d.txt"]),
        ("'q'", ["'q'.txt"]),
    ],
)
def test_special_characters_are_literal(add_document, search, q, expected):
    for name in ("100% done.txt", "100 done.txt", "a_b.txt", "axb.txt", "'q'.txt"):
        add_document(name)
    add_document(r"c\d.txt")

    assert filenames(search(q, scope="name")) == expected


@pytest.mark.parametrize("status", ["processing", "failed"])
def test_names_of_unready_documents(add_document, search, status):
    add_document("apple.txt", "apple banana", status=status)

    [result] = search("apple")["results"]

    assert (result["status"], result["matched_in"]) == (status, ["name"])
    assert (result["hits"], result["match_count"]) == ([], 0)
    assert search("banana")["total"] == 0
    assert search("apple", scope="content")["total"] == 0


def test_names_of_shared_documents(client, alice, add_document, search):
    document_id = add_document("apple.txt", status="processing")
    add_document("apple private.txt")
    bob = auth_headers(client, "bob@example.com")
    carol = auth_headers(client, "carol@example.com")
    assert search("apple", headers=bob)["total"] == 0

    client.post(
        f"/documents/{document_id}/shares",
        headers=alice,
        json={"email": "bob@example.com", "permission": "edit"},
    )

    [result] = search("apple", headers=bob)["results"]
    assert (result["filename"], result["access"]) == ("apple.txt", "edit")
    assert search("apple", headers=carol)["total"] == 0
    assert search("apple")["total"] == 2


def test_match_in_both(add_document, search):
    add_document("Apple.txt", "apple", "apple pie")

    body = search("apple")

    assert body["total"] == 1
    [result] = body["results"]
    assert result["matched_in"] == ["name", "content"]
    assert result["match_count"] == len(result["hits"]) == 2
    assert result["best_score"] > 0
    assert result["filename_highlighted"] == "<mark>Apple</mark>.txt"


def test_content_match_has_no_highlighted_name(add_document, search):
    add_document("a&b.txt", "apple")

    [result] = search("apple")["results"]

    assert result["matched_in"] == ["content"]
    assert result["filename_highlighted"] == "a&amp;b.txt"


def test_html_in_filename_is_escaped(add_document, search):
    add_document("<b>x</b>.txt")

    [result] = search("<b>x")["results"]

    assert result["filename"] == "<b>x</b>.txt"
    assert result["filename_highlighted"] == "<mark>&lt;b&gt;x</mark>&lt;/b&gt;.txt"


@pytest.mark.parametrize("q", ["Report.txt", '"report.txt"'])
def test_name_order(add_document, search, q):
    add_document("exact content.txt", "report.txt " * 5, day=9)
    add_document("my report.txt", day=8)
    add_document("report.txt.txt", day=7)
    add_document("report.txt 2.txt", "report.txt", day=1)  # its content matches too
    add_document("REPORT.txt", day=1)

    assert filenames(search(q)) == [
        "REPORT.txt",
        "report.txt 2.txt",
        "report.txt.txt",
        "my report.txt",
        "exact content.txt",
    ]


def test_equal_name_matches_are_newest_first(add_document, search):
    add_document("apple old.txt", day=1)
    add_document("apple new.txt", day=2)

    assert filenames(search("apple")) == ["apple new.txt", "apple old.txt"]


def test_scope(client, alice, add_document, search):
    add_document("apple.txt", "banana", day=1)
    add_document("banana.txt", "apple", day=2)
    add_document("apple apple.txt", "apple", day=3)

    # Through the cache, which must keep them apart
    for _ in range(2):
        assert len(filenames(search("apple"))) == 3
        assert search("apple", scope="all") == search("apple")
        by_name = search("apple", scope="name")
        by_content = search("apple", scope="content")
        assert filenames(by_name) == ["apple apple.txt", "apple.txt"]
        assert by_name["total"] == by_content["total"] == 2
        assert {*filenames(by_content)} == {"apple apple.txt", "banana.txt"}
        assert all(r["matched_in"] == ["name"] for r in by_name["results"])
        assert all(r["hits"] == [] for r in by_name["results"])
        assert all(r["matched_in"] == ["content"] for r in by_content["results"])
        assert all("<mark>" not in r["filename_highlighted"] for r in by_content["results"])

    response = client.get("/search", headers=alice, params={"q": "apple", "scope": "x"})
    assert response.status_code == 422


def test_pagination_over_names_and_contents(add_document, search):
    add_document("content.txt", "apple")
    add_document("apple.txt", "apple")
    add_document("my apple.txt", status="failed")

    pages = [search("apple", limit=1, offset=offset) for offset in range(4)]

    assert [filenames(page) for page in pages] == [
        ["apple.txt"], ["my apple.txt"], ["content.txt"], [],
    ]
    assert {page["total"] for page in pages} == {3}


def test_renamed_document(client, alice, add_document, search):
    document_id = add_document("apple.txt")
    assert search("apple")["total"] == 1
    assert search("pear")["total"] == 0  # both are cached now

    response = client.patch(
        f"/documents/{document_id}", headers=alice, json={"filename": "pear.txt"}
    )

    assert response.status_code == 200
    assert search("apple")["total"] == 0
    assert filenames(search("pear")) == ["pear.txt"]


def test_uploaded_document(client, alice, search):
    assert search("apple")["total"] == 0  # cached now

    client.post(
        "/documents", headers=alice, files={"file": ("apple.txt", b"x", "text/plain")}
    )

    [result] = search("apple")["results"]
    assert result["status"] == "processing"


def test_deleted_document(client, alice, add_document, search):
    document_id = add_document("apple.txt", "apple")
    assert search("apple")["total"] == 1

    client.delete(f"/documents/{document_id}", headers=alice)

    assert search("apple")["total"] == 0


def test_name_index_can_be_used(postgres_engine):
    with postgres_engine.begin() as connection:
        connection.execute(text("SET LOCAL enable_seqscan = off"))
        plan = connection.scalars(
            text(
                "EXPLAIN SELECT id FROM documents "
                r"WHERE lower(filename) LIKE lower('%apple%') ESCAPE '\'"
            )
        ).all()
    assert "ix_documents_filename_trgm" in "\n".join(plan)


# --- Migrations ---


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


def test_indexes_exist(postgres_engine):
    with postgres_engine.connect() as connection:
        rows = connection.execute(
            text("SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = 'public'")
        )
        indexes = {name: definition for name, definition in rows}

    for name, parts in {
        "ix_documents_processing": ["(status, updated_at)", "'processing'"],
        "ix_documents_owner_id_created_at": ["(owner_id, created_at DESC)"],
        "ix_webhook_deliveries_pending": ["(status, next_attempt_at)", "'pending'"],
        "ix_webhook_deliveries_created_at": ["(created_at)"],
        "ix_audit_events_actor_user_id": ["(actor_user_id)"],
    }.items():
        for part in parts:
            assert part in indexes[name]


def test_latest_migrations_can_be_undone(postgres_engine, alembic_config):
    command.downgrade(alembic_config, "c8508e6fa618")
    try:
        columns = inspect(postgres_engine).get_columns("documents")
        assert "started_at" not in [column["name"] for column in columns]
    finally:
        command.upgrade(alembic_config, "head")
    command.check(alembic_config)
