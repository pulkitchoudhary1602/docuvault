import re
import uuid
from pathlib import PurePosixPath
from typing import BinaryIO

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import Document
from app.services.storage import StorageService

ALLOWED_TYPES = {
    ".pdf": "application/pdf",
    ".txt": "text/plain",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}
MAX_STEM_BYTES = 150  # storage servers limit each part of a key to 255 bytes


class UnsupportedFileTypeError(Exception):
    """The file is not one of the allowed types."""


class EmptyFileError(Exception):
    """The file has no content."""


class FileTooLargeError(Exception):
    """The file is larger than MAX_UPLOAD_MB."""


def clean_filename(filename: str) -> str:
    """Keep only the base name, and replace unusual characters with "_"."""
    name = filename.replace("\\", "/").split("/")[-1]
    name = re.sub(r"[^\w.\- ()]", "_", name).strip(" .")
    path = PurePosixPath(name)
    # Cut by bytes, not characters; "ignore" drops a character cut in half.
    stem = path.stem.encode()[:MAX_STEM_BYTES].decode(errors="ignore")
    return stem + path.suffix


def check_file_type(filename: str, content_type: str | None) -> str:
    """Return the file's content type, or raise UnsupportedFileTypeError."""
    expected = ALLOWED_TYPES.get(PurePosixPath(filename).suffix.lower())
    # Drop parameters: "text/plain; charset=utf-8" becomes "text/plain".
    actual = (content_type or "").split(";")[0].strip().lower()
    if expected is None or actual != expected:
        raise UnsupportedFileTypeError
    return expected


def create_document(
    db: Session,
    storage: StorageService,
    owner_id: uuid.UUID,
    fileobj: BinaryIO,
    filename: str,
    content_type: str | None,
    size_bytes: int,
) -> Document:
    filename = clean_filename(filename)
    content_type = check_file_type(filename, content_type)
    if size_bytes == 0:
        raise EmptyFileError
    if size_bytes > settings.MAX_UPLOAD_MB * 1024 * 1024:
        raise FileTooLargeError

    document_id = uuid.uuid4()
    key = f"{owner_id}/{document_id}/{filename}"
    storage.upload(fileobj, key, content_type)

    document = Document(
        id=document_id,
        owner_id=owner_id,
        filename=filename,
        content_type=content_type,
        size_bytes=size_bytes,
        storage_key=key,
        status="processing",
    )
    try:
        db.add(document)
        db.commit()
    except Exception:
        # Don't leave a file behind that no row points to.
        db.rollback()
        storage.delete(key)
        raise
    db.refresh(document)
    return document


def list_documents(
    db: Session, owner_id: uuid.UUID, limit: int, offset: int
) -> tuple[list[Document], int]:
    """Return one page of the owner's documents, newest first, and the total count."""
    owned = Document.owner_id == owner_id
    total = db.scalar(select(func.count()).select_from(Document).where(owned)) or 0
    items = db.scalars(
        select(Document)
        .where(owned)
        .order_by(Document.created_at.desc(), Document.id)
        .limit(limit)
        .offset(offset)
    ).all()
    return list(items), total


def get_document(
    db: Session, owner_id: uuid.UUID, document_id: uuid.UUID
) -> Document | None:
    """Return the document, or None if it doesn't exist or has another owner."""
    return db.scalar(
        select(Document).where(
            Document.id == document_id, Document.owner_id == owner_id
        )
    )


def delete_document(db: Session, storage: StorageService, document: Document) -> None:
    # File first: if the row delete then fails, the request can simply be retried.
    storage.delete(document.storage_key)
    db.delete(document)
    db.commit()
