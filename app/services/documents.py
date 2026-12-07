import logging
import re
import uuid
from pathlib import PurePosixPath
from typing import BinaryIO

from redis import Redis
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.audit_actions import Action
from app.core.config import settings
from app.models import Document, User
from app.services import audit
from app.services.access import DocumentNotFoundError
from app.services.cache import bump_document_audience
from app.services.events import emit_to_all
from app.services.extraction import DOCX, PDF, TXT
from app.services.notifications import DOCUMENT_DELETED, DOCUMENT_RENAMED, EventBus
from app.services.storage import StorageService
from app.tasks.documents import process_document

logger = logging.getLogger(__name__)

ALLOWED_TYPES = {
    ".pdf": PDF,
    ".txt": TXT,
    ".docx": DOCX,
}
MAX_STEM_BYTES = 150  # storage servers limit each part of a key to 255 bytes


class UnsupportedFileTypeError(Exception):
    """The file is not one of the allowed types."""


class EmptyFileError(Exception):
    """The file has no content."""


class FileTooLargeError(Exception):
    """The file is larger than MAX_UPLOAD_MB."""


class InvalidFilenameError(Exception):
    """The filename has no usable characters."""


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
    owner: User,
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
    key = f"{owner.id}/{document_id}/{filename}"
    storage.upload(fileobj, key, content_type)

    document = Document(
        id=document_id,
        owner_id=owner.id,
        filename=filename,
        content_type=content_type,
        size_bytes=size_bytes,
        storage_key=key,
        status="processing",
    )
    try:
        db.add(document)
        audit.record(db, Action.DOCUMENT_UPLOADED, document, actor=owner)
        db.commit()
    except Exception:
        # Don't leave a file behind that no row points to.
        db.rollback()
        storage.delete(key)
        raise
    db.refresh(document)
    enqueue_processing(db, document)
    return document


def enqueue_processing(db: Session, document: Document) -> None:
    """Ask the background worker to extract the document's text."""
    try:
        process_document.delay(str(document.id))
    except Exception:  # Redis is down
        logger.exception("Document %s: could not queue processing", document.id)
        document.status = "failed"
        document.error_message = "could not queue processing"
        audit.record(
            db,
            Action.DOCUMENT_FAILED,
            document,
            details={"reason": document.error_message},
        )
        db.commit()
        db.refresh(document)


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


def new_display_name(new_name: str, old_name: str) -> str:
    """Clean up a new filename, and give it the old one's extension."""
    path = PurePosixPath(clean_filename(new_name))
    # Only drop real extensions: in "report.v2", the ".v2" is part of the name.
    stem = path.stem if path.suffix.lower() in ALLOWED_TYPES else path.name
    if not stem.strip(" ."):
        raise InvalidFilenameError
    return clean_filename(stem + PurePosixPath(old_name).suffix)


def lock_document(db: Session, document: Document) -> None:
    """Reload the document, and make others who want to change it wait until we commit.

    Otherwise two requests at once could both, for example, record that they deleted it.
    """
    locked = db.scalar(
        select(Document)
        .where(Document.id == document.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if locked is None:
        raise DocumentNotFoundError


def rename_document(
    db: Session,
    redis: Redis,
    bus: EventBus,
    document: Document,
    actor: User,
    filename: str,
) -> None:
    """Change the filename users see. The stored file keeps its key."""
    lock_document(db, document)
    old_name = document.filename
    filename = new_display_name(filename, old_name)
    if filename == old_name:
        return
    with bump_document_audience(db, redis, document) as audience:
        document.filename = filename
        audit.record(
            db,
            Action.DOCUMENT_RENAMED,
            document,
            actor=actor,
            details={"old_name": old_name, "new_name": filename},
        )
        db.commit()
    data = {
        "document_id": str(document.id),
        "filename": filename,
        "old_filename": old_name,
    }
    emit_to_all(db, bus, audience, DOCUMENT_RENAMED, data)
    db.refresh(document)


def delete_document(
    db: Session,
    storage: StorageService,
    redis: Redis,
    bus: EventBus,
    document: Document,
    actor: User,
) -> None:
    lock_document(db, document)
    data = {"document_id": str(document.id), "filename": document.filename}
    with bump_document_audience(db, redis, document) as audience:
        audit.record(db, Action.DOCUMENT_DELETED, document, actor=actor)
        # File first: if the row delete then fails, the request can be retried.
        storage.delete(document.storage_key)
        db.delete(document)
        db.commit()
    emit_to_all(db, bus, audience, DOCUMENT_DELETED, data)
