import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import JSON, DateTime, ForeignKey, Index, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class AuditEvent(Base):
    """Something that happened to a document. Never changed afterwards.

    Emails and filenames are copies, and owner_id and document_id are not foreign keys, so
    that the history outlives what it's about.
    """

    __tablename__ = "audit_events"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        # Not just now() in the database, which is when the transaction started.
        default=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
    )
    owner_id: Mapped[uuid.UUID] = mapped_column()  # the document's owner
    # Who did it. None for the system, and for people who used a public link.
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    actor_email: Mapped[str | None] = mapped_column(Text)
    document_id: Mapped[uuid.UUID] = mapped_column()
    document_filename: Mapped[str] = mapped_column(Text)
    action: Mapped[str] = mapped_column(Text)
    target_email: Mapped[str | None] = mapped_column(Text)
    details: Mapped[dict[str, Any]] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"), default=dict
    )
    request_id: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        Index("ix_audit_events_owner_id_created_at", owner_id, created_at.desc()),
        Index("ix_audit_events_document_id_created_at", document_id, created_at.desc()),
        Index("ix_audit_events_created_at", created_at),  # for the sweeper
    )
