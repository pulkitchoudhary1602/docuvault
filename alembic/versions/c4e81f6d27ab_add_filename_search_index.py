"""add filename search index

Revision ID: c4e81f6d27ab
Revises: 082393d6ba2e
Create Date: 2026-12-07 21:00:00

"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = 'c4e81f6d27ab'
down_revision: Union[str, Sequence[str], None] = '082393d6ba2e'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    op.execute(
        "CREATE INDEX ix_documents_filename_trgm "
        "ON documents USING GIN (lower(filename) gin_trgm_ops)"
    )


def downgrade() -> None:
    """Downgrade schema."""
    # The extension stays, because something else may use it.
    op.execute("DROP INDEX ix_documents_filename_trgm")
