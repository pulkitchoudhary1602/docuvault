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
from app.services.notifications import (
    DOCUMENT_DELETED,
    DOCUMENT_PROCESSED,
    DOCUMENT_RENAMED,
    EventBus,
)
from app.services.storage import StorageService
from app.tasks.documents import process_document

logger = logging.getLogger(__name__)

ALLOWED_TYPES = {
    ".pdf": PDF,
    ".txt": TXT,
    ".docx": DOCX,
}
# What files of these types start with. Text files can start with anything.
SIGNATURES = {PDF: b"%PDF-", DOCX: b"PK\x03\x04"}

MAX_STEM_BYTES = 150  # storage servers limit each part of a key to 255 bytes


class UnsupportedFileTypeError(Exception):
    """The file is not one of the allowed types."""


class WrongSignatureError(Exception):
    """The file's content is not what its type says."""


class DocumentNotFailedError(Exception):
    """Only documents whose processing failed can be processed again."""


class EmptyFileError(Exception):
    """The file has no content."""


class FileTooLargeError(Exception):
    """The file is larger than MAX_UPLOAD_MB."""


class StorageQuotaExceededError(Exception):
    """The user's documents would be larger than USER_STORAGE_QUOTA_MB."""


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


def check_signature(fileobj: BinaryIO, content_type: str) -> None:
    signature = SIGNATURES.get(content_type, b"")
    start = fileobj.read(len(signature))
    fileobj.seek(0)
    if start != signature:
        raise WrongSignatureError


def check_quota(db: Session, owner_id: uuid.UUID, size_bytes: int) -> None:
    """Raise StorageQuotaExceededError if there's no space for another file."""
    quota = settings.USER_STORAGE_QUOTA_MB * 1024 * 1024
    if not quota:
        return
    used = db.scalar(
        select(func.coalesce(func.sum(Document.size_bytes), 0)).where(
            Document.owner_id == owner_id
        )
    )
    if used + size_bytes > quota:
        raise StorageQuotaExceededError


def lock_quota(db: Session, owner_id: uuid.UUID) -> None:
    """Make the user's other uploads wait until we commit, so they can't share the same space."""
    if settings.USER_STORAGE_QUOTA_MB:
        # key_share: doesn't block others that only refer to the user.
        db.execute(
            select(User.id).where(User.id == owner_id).with_for_update(key_share=True)
        )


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
    check_signature(fileobj, content_type)

    owner_id, document_id = owner.id, uuid.uuid4()
    check_quota(db, owner_id, size_bytes)
    key = f"{owner_id}/{document_id}/{filename}"
    # Give back the database connection. Storage may be slow, and others need it.
    db.rollback()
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
        # Again, because there may have been other uploads meanwhile.
        lock_quota(db, owner_id)
        check_quota(db, owner_id, size_bytes)
        db.add(document)
        audit.record(db, Action.DOCUMENT_UPLOADED, document, actor=owner)
        db.commit()
    except Exception:
        # Don't leave a file behind that no row points to.
        db.rollback()
        delete_file(storage, document_id, key)
        raise
    enqueue_processing(document_id)
    db.refresh(document)
    return document


def delete_file(storage: StorageService, document_id: uuid.UUID, key: str) -> None:
    """Never raises: a file without a document only wastes space."""
    try:
        storage.delete(key)
    except Exception:
        logger.exception("Document %s: could not delete the file", document_id)


def enqueue_processing(document_id: uuid.UUID) -> None:
    """Ask the background worker to extract the document's text.

    Call right after a commit: Redis may be slow, and no database connection should wait for it.
    """
    try:
        process_document.delay(str(document_id))
    except Exception:  # Redis is down
        # The document stays in "processing", and the sweeper queues it later.
        logger.exception("Document %s: could not queue processing", document_id)


def reprocess_document(
    db: Session, redis: Redis, bus: EventBus, document: Document, actor: User
) -> None:
    """Process a failed document again."""
    lock_document(db, document)
    if document.status != "failed":
        raise DocumentNotFailedError
    document_id = document.id
    with bump_document_audience(db, redis, document) as audience:
        document.status = "processing"
        document.error_message = None
        document.started_at = None
        document.requeue_count = 0
        audit.record(db, Action.DOCUMENT_REPROCESS_REQUESTED, document, actor=actor)
        data = {
            "document_id": str(document_id),
            "filename": document.filename,
            "status": document.status,
            "page_count": document.page_count,
            "error_message": None,
        }
        db.commit()
    # Before queueing, or the event about the result could come first.
    emit_to_all(db, bus, audience, DOCUMENT_PROCESSED, data)
    enqueue_processing(document_id)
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
    document_id, key = document.id, document.storage_key
    data = {"document_id": str(document_id), "filename": document.filename}
    with bump_document_audience(db, redis, document) as audience:
        audit.record(db, Action.DOCUMENT_DELETED, document, actor=actor)
        db.delete(document)
        db.commit()
    emit_to_all(db, bus, audience, DOCUMENT_DELETED, data)
    # Last, because storage may be slow, and nothing must be locked meanwhile.
    delete_file(storage, document_id, key)
