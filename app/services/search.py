import html
import re
import uuid
from collections import defaultdict

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import TSVECTOR
from sqlalchemy.orm import Session

from app.models import Document, DocumentShare, User
from app.schemas.search import SearchDocument, SearchHit, SearchScope
from app.services.name_matching import (
    NameQuery,
    escape_like,
    highlight_filename,
    parse_name_query,
)

MAX_HITS_PER_DOCUMENT = 3

# search_vector exists only in Postgres, not in the DocumentPage model (the other
# tests use SQLite), so describe the table here.
pages = sa.table(
    "document_pages",
    sa.column("id", sa.Uuid),
    sa.column("document_id", sa.Uuid),
    sa.column("page_number", sa.Integer),
    sa.column("content", sa.Text),
    sa.column("search_vector", TSVECTOR),
)

ENGLISH = sa.literal_column("'english'")
SIMPLE = sa.literal_column("'simple'")  # like 'english', but without stemming

# Stands for the last word while the rest of the query is parsed
PLACEHOLDER = "docuvaultlastword"

# Postgres marks matches with these control characters. They become <mark> tags only
# after the text is escaped, so HTML inside a document can never get through.
MARK_START, MARK_END = "\x02", "\x03"
HEADLINE_OPTIONS = (
    f"StartSel={MARK_START}, StopSel={MARK_END}, "
    "MaxWords=35, MinWords=15, MaxFragments=1"
)


def accessible_documents_filter(user: User) -> sa.ColumnElement[bool]:
    """The documents this user may search: their own, and those shared with them."""
    shared_ids = sa.select(DocumentShare.document_id).where(
        DocumentShare.user_id == user.id
    )
    return sa.or_(Document.owner_id == user.id, Document.id.in_(shared_ids))


def split_last_word(q: str) -> tuple[str, str] | None:
    """Split off the last word, if it may be the beginning of a longer one."""
    words = q.split()
    if not words:
        return None
    raw = words[-1]
    rest = " ".join(words[:-1])
    # An odd number of quotes means that the word is inside a phrase.
    if raw.startswith("-") or '"' in raw or rest.count('"') % 2 == 1:
        return None
    word = re.sub(r"^[\W_]+|[\W_]+$", "", raw).lower()
    if len(word) < 2 or word == "or" or not word.isalnum():
        return None
    return rest, word


def content_queries(q: str) -> tuple[sa.ColumnElement, sa.ColumnElement]:
    """Return two tsqueries: for whole words, and one that also takes the last word as a
    prefix, so that "pyth" finds "Python"."""
    tsquery = sa.func.websearch_to_tsquery
    whole = tsquery(ENGLISH, q)
    split = split_last_word(q)
    if split is None:
        return whole, whole

    rest, word = split
    either = sa.func.tsquery_or
    # The index has stems, so try the word as it is and its stem. split_last_word() made
    # sure that it only has letters and digits, or ":*" could be a syntax error.
    last_word = either(
        tsquery(ENGLISH, word),
        either(
            sa.func.to_tsquery(SIMPLE, f"{word}:*"),
            sa.func.to_tsquery(ENGLISH, f"{word}:*"),
        ),
    )
    # Postgres puts the last word in the right place, for example after an OR.
    with_prefix = sa.func.ts_rewrite(
        tsquery(ENGLISH, f"{rest} {PLACEHOLDER}"),
        tsquery(ENGLISH, PLACEHOLDER),
        last_word,
    )
    return whole, either(whole, with_prefix)


def name_matches(user: User, q: str, name_query: NameQuery) -> sa.Select:
    """The documents whose filename matches. A lower rank is a better match."""
    # This must be exactly what's in the index, or Postgres can't use it.
    name = sa.func.lower(Document.filename)

    def like(pattern: str) -> sa.ColumnElement[bool]:
        # lower() again: for a few letters, Postgres and Python disagree.
        return name.like(sa.func.lower(pattern), escape="\\")

    def contains(token: str) -> sa.ColumnElement[bool]:
        return like(f"%{escape_like(token)}%")

    if not name_query.positive:
        return sa.select(Document.id, sa.literal(0).label("rank")).where(sa.false())

    first = name_query.positive[0]
    full_names = [" ".join(q.split())]
    if len(name_query.positive) == 1:
        full_names.append(first)  # without the quotes of a phrase
    rank = sa.case(
        (sa.or_(*(name == sa.func.lower(full) for full in full_names)), 0),
        (like(f"{escape_like(first)}%"), 1),
        else_=2,
    )
    return sa.select(Document.id, rank.label("rank")).where(
        accessible_documents_filter(user),
        *(contains(token) for token in name_query.positive),
        *(sa.not_(contains(token)) for token in name_query.negative),
    )


def search_documents(
    db: Session,
    user: User,
    q: str,
    limit: int,
    offset: int,
    scope: SearchScope = "all",
) -> tuple[list[SearchDocument], int]:
    """Return one page of matching documents, best first, and the total count."""
    q = q.replace("\x00", "")  # Postgres rejects NUL characters
    whole_words, query = content_queries(q)
    matches = pages.c.search_vector.op("@@", is_comparison=True)
    # Pages that match only by prefix come last. 32 makes their rank less than 1.
    rank = sa.case(
        (
            matches(whole_words),
            1 + sa.func.ts_rank_cd(pages.c.search_vector, query, type_=sa.Float),
        ),
        else_=sa.func.ts_rank_cd(pages.c.search_vector, query, 32, type_=sa.Float),
    )
    name_query = parse_name_query(q) if scope != "content" else NameQuery()

    by_name = name_matches(user, q, name_query).subquery()
    by_content = (
        sa.select(
            pages.c.document_id,
            sa.func.count().label("match_count"),
            sa.func.max(rank).label("best_score"),
        )
        .join(Document, Document.id == pages.c.document_id)
        .where(
            matches(query),
            Document.status == "ready",
            accessible_documents_filter(user),
            sa.true() if scope != "name" else sa.false(),
        )
        .group_by(pages.c.document_id)
        .subquery()
    )
    # A full join keeps the documents that are only on one side, too.
    combined = (
        sa.select(
            sa.func.coalesce(by_name.c.id, by_content.c.document_id).label("id"),
            by_name.c.rank.label("name_rank"),  # NULL: the name doesn't match
            sa.func.coalesce(by_content.c.match_count, 0).label("match_count"),
            by_content.c.best_score,  # NULL: the contents don't match
        )
        .select_from(
            sa.join(by_name, by_content, by_name.c.id == by_content.c.document_id, full=True)
        )
        .subquery()
    )
    total = db.scalar(sa.select(sa.func.count()).select_from(combined)) or 0
    documents = db.execute(
        sa.select(
            Document.id,
            Document.filename,
            Document.content_type,
            Document.status,
            sa.case(
                (Document.owner_id == user.id, "owner"),
                else_=DocumentShare.permission,
            ).label("access"),
            combined.c.name_rank,
            combined.c.match_count,
            combined.c.best_score,
        )
        .join(combined, combined.c.id == Document.id)
        .outerjoin(
            DocumentShare,
            sa.and_(
                DocumentShare.document_id == Document.id,
                DocumentShare.user_id == user.id,
            ),
        )
        .order_by(
            combined.c.name_rank.asc().nulls_last(),
            combined.c.best_score.desc().nulls_last(),
            Document.created_at.desc(),
            Document.id,
        )
        .limit(limit)
        .offset(offset)
    ).all()

    content_ids = [row.id for row in documents if row.match_count > 0]
    hits = find_hits(db, query, matches(query), rank, content_ids)
    results = []
    for row in documents:
        in_name, in_content = row.name_rank is not None, row.match_count > 0
        results.append(
            SearchDocument(
                document_id=row.id,
                filename=row.filename,
                filename_highlighted=highlight_filename(
                    row.filename, name_query.positive if in_name else []
                ),
                content_type=row.content_type,
                access=row.access,
                status=row.status,
                matched_in=["name"] * in_name + ["content"] * in_content,
                match_count=row.match_count,
                best_score=row.best_score or 0,
                hits=hits.get(row.id, []),
            )
        )
    return results, total


def find_hits(
    db: Session,
    query: sa.ColumnElement,
    matches: sa.ColumnElement[bool],
    rank: sa.ColumnElement[float],
    document_ids: list[uuid.UUID],
) -> dict[uuid.UUID, list[SearchHit]]:
    """Return the best-matching pages of each document, with snippets."""
    hits: dict[uuid.UUID, list[SearchHit]] = defaultdict(list)
    if not document_ids:
        return hits

    # Number each document's pages 1, 2, 3... from best to worst.
    ranked = (
        sa.select(
            pages.c.id,
            rank.label("score"),
            sa.func.row_number()
            .over(
                partition_by=pages.c.document_id,
                order_by=(rank.desc(), pages.c.page_number),
            )
            .label("position"),
        )
        .where(matches, pages.c.document_id.in_(document_ids))
        .subquery()
    )
    # ts_headline is slow, so it only runs for the top pages.
    rows = db.execute(
        sa.select(
            pages.c.document_id,
            pages.c.page_number,
            ranked.c.score,
            sa.func.ts_headline(
                ENGLISH, pages.c.content, query, sa.literal(HEADLINE_OPTIONS)
            ).label("headline"),
        )
        .join(ranked, ranked.c.id == pages.c.id)
        .where(ranked.c.position <= MAX_HITS_PER_DOCUMENT)
        .order_by(pages.c.document_id, ranked.c.position)
    )
    for row in rows:
        hits[row.document_id].append(
            SearchHit(
                page_number=row.page_number,
                score=row.score,
                snippet=make_snippet(row.headline),
            )
        )
    return hits


def make_snippet(headline: str) -> str:
    return (
        html.escape(headline)
        .replace(MARK_START, "<mark>")
        .replace(MARK_END, "</mark>")
    )
