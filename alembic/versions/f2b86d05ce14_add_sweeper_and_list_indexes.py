"""add sweeper and list indexes

Revision ID: f2b86d05ce14
Revises: a4d1c7e93b58
Create Date: 2026-12-08 12:05:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'f2b86d05ce14'
down_revision: Union[str, Sequence[str], None] = 'a4d1c7e93b58'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_index('ix_documents_processing', 'documents', ['status', 'updated_at'], postgresql_where=sa.text("status = 'processing'"))
    op.create_index('ix_documents_owner_id_created_at', 'documents', ['owner_id', sa.literal_column('created_at DESC')])
    op.create_index('ix_webhook_deliveries_pending', 'webhook_deliveries', ['status', 'next_attempt_at'], postgresql_where=sa.text("status = 'pending'"))
    op.create_index('ix_webhook_deliveries_created_at', 'webhook_deliveries', ['created_at'])
    op.create_index('ix_audit_events_actor_user_id', 'audit_events', ['actor_user_id'])


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index('ix_audit_events_actor_user_id', table_name='audit_events')
    op.drop_index('ix_webhook_deliveries_created_at', table_name='webhook_deliveries')
    op.drop_index('ix_webhook_deliveries_pending', table_name='webhook_deliveries')
    op.drop_index('ix_documents_owner_id_created_at', table_name='documents')
    op.drop_index('ix_documents_processing', table_name='documents')
