"""add full text search

Revision ID: b7d2f4a91c35
Revises: e88a9d40661a
Create Date: 2026-12-07 17:00:00

"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = 'b7d2f4a91c35'
down_revision: Union[str, Sequence[str], None] = 'e88a9d40661a'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # GENERATED: Postgres fills in this column whenever content changes.
    op.execute(
        "ALTER TABLE document_pages ADD COLUMN search_vector tsvector "
        "GENERATED ALWAYS AS (to_tsvector('english', content)) STORED"
    )
    op.execute(
        "CREATE INDEX ix_document_pages_search_vector "
        "ON document_pages USING GIN (search_vector)"
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("DROP INDEX ix_document_pages_search_vector")
    op.execute("ALTER TABLE document_pages DROP COLUMN search_vector")
