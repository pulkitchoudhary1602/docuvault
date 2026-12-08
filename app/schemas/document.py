import uuid
from datetime import datetime
from typing import Any, Self

from pydantic import BaseModel, Field

from app.models import Document
from app.schemas.text import SafeText
from app.services.access import Access


class DocumentRead(BaseModel):
    id: uuid.UUID
    filename: str
    content_type: str
    size_bytes: int
    status: str
    error_message: str | None
    page_count: int | None
    ocr_used: bool  # the text of at least one page was read from an image
    ocr_truncated: bool  # there were too many such pages
    created_at: datetime
    updated_at: datetime
    access: Access  # what the current user may do with it

    @classmethod
    def from_document(cls, document: Document, access: Access, **extra: Any) -> Self:
        return cls(
            id=document.id,
            filename=document.filename,
            content_type=document.content_type,
            size_bytes=document.size_bytes,
            status=document.status,
            error_message=document.error_message,
            page_count=document.page_count,
            ocr_used=document.ocr_used,
            ocr_truncated=document.ocr_truncated,
            created_at=document.created_at,
            updated_at=document.updated_at,
            access=access,
            **extra,
        )


class SharedDocumentRead(DocumentRead):
    owner_email: str


class DocumentUpdate(BaseModel):
    filename: SafeText = Field(min_length=1, max_length=255)


class DocumentList(BaseModel):
    items: list[DocumentRead]
    total: int
    limit: int
    offset: int


class SharedDocumentList(BaseModel):
    items: list[SharedDocumentRead]
    total: int
    limit: int
    offset: int


class DownloadUrl(BaseModel):
    url: str
    expires_in: int  # seconds
