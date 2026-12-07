from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import CheckConstraint, ForeignKey, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base

if TYPE_CHECKING:  # avoids a circular import at runtime
    from app.models.document import Document


class DocumentPage(Base):
    """The text of one page of a document."""

    __tablename__ = "document_pages"
    __table_args__ = (
        UniqueConstraint(
            "document_id", "page_number", name="uq_document_pages_document_id_page_number"
        ),
        CheckConstraint("source IN ('text', 'ocr')", name="ck_document_pages_source"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    document_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), index=True
    )
    page_number: Mapped[int]  # starts at 1
    content: Mapped[str] = mapped_column(Text)
    # How the text was obtained: "text" was in the file, "ocr" was read from an image
    source: Mapped[str] = mapped_column(Text, default="text", server_default="text")

    document: Mapped[Document] = relationship(back_populates="pages")
