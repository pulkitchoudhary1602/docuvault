import html
import uuid
from collections import defaultdict

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import TSVECTOR
from sqlalchemy.orm import Session

from app.models import Document, DocumentShare, User
from app.schemas.search import SearchDocument, SearchHit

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


def search_documents(
    db: Session, user: User, q: str, limit: int, offset: int
) -> tuple[list[SearchDocument], int]:
    """Return one page of matching documents, best first, and the total count."""
    # Postgres rejects NUL characters.
    query = sa.func.websearch_to_tsquery(ENGLISH, q.replace("\x00", ""))
    matches = pages.c.search_vector.op("@@", is_comparison=True)(query)
    rank = sa.func.ts_rank_cd(pages.c.search_vector, query, type_=sa.Float)

    grouped = (
        sa.select(
            pages.c.document_id,
            sa.func.count().label("match_count"),
            sa.func.max(rank).label("best_score"),
        )
        .join(Document, Document.id == pages.c.document_id)
        .where(matches, Document.status == "ready", accessible_documents_filter(user))
        .group_by(pages.c.document_id)
        .subquery()
    )
    total = db.scalar(sa.select(sa.func.count()).select_from(grouped)) or 0
    documents = db.execute(
        sa.select(
            Document.id,
            Document.filename,
            Document.content_type,
            sa.case(
                (Document.owner_id == user.id, "owner"),
                else_=DocumentShare.permission,
            ).label("access"),
            grouped.c.match_count,
            grouped.c.best_score,
        )
        .join(grouped, grouped.c.document_id == Document.id)
        .outerjoin(
            DocumentShare,
            sa.and_(
                DocumentShare.document_id == Document.id,
                DocumentShare.user_id == user.id,
            ),
        )
        .order_by(
            grouped.c.best_score.desc(), Document.created_at.desc(), Document.id
        )
        .limit(limit)
        .offset(offset)
    ).all()

    hits = find_hits(db, query, matches, rank, [row.id for row in documents])
    results = [
        SearchDocument(
            document_id=row.id,
            filename=row.filename,
            content_type=row.content_type,
            access=row.access,
            match_count=row.match_count,
            best_score=row.best_score,
            hits=hits[row.id],
        )
        for row in documents
    ]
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
