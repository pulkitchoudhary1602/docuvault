from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Text,
    false,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base

if TYPE_CHECKING:  # avoids a circular import at runtime
    from app.models.document_page import DocumentPage
    from app.models.document_share import DocumentShare
    from app.models.user import User


class Document(Base):
    __tablename__ = "documents"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    owner_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    filename: Mapped[str] = mapped_column(Text)
    content_type: Mapped[str] = mapped_column(Text)
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    storage_key: Mapped[str] = mapped_column(Text, unique=True)
    status: Mapped[str] = mapped_column(Text, default="processing")
    error_message: Mapped[str | None] = mapped_column(Text)
    page_count: Mapped[int | None]
    ocr_used: Mapped[bool] = mapped_column(default=False, server_default=false())
    # Some scanned pages were not read, because there were too many
    ocr_truncated: Mapped[bool] = mapped_column(default=False, server_default=false())
    # When a worker began to process it. None while it waits in the queue.
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # How often the sweeper has restarted the processing
    requeue_count: Mapped[int] = mapped_column(default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    # passive_deletes: let the database's ON DELETE CASCADE remove pages and shares.
    pages: Mapped[list[DocumentPage]] = relationship(
        back_populates="document",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="DocumentPage.page_number",
    )
    shares: Mapped[list[DocumentShare]] = relationship(
        back_populates="document", cascade="all, delete-orphan", passive_deletes=True
    )
    owner: Mapped[User] = relationship(back_populates="documents")

    __table_args__ = (
        CheckConstraint(
            "status IN ('processing', 'ready', 'failed')", name="ck_documents_status"
        ),
        Index("ix_documents_owner_id_created_at", owner_id, created_at.desc()),
        Index(
            "ix_documents_processing",  # for the sweeper
            status,
            updated_at,
            postgresql_where=text("status = 'processing'"),
        ),
    )
