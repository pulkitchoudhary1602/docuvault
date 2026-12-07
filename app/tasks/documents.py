import logging
import uuid

from botocore.exceptions import BotoCoreError, ClientError
from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import delete
from sqlalchemy.exc import InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.orm import Session

from app.core.audit_actions import Action
from app.core.redis import get_redis
from app.db.session import SessionLocal
from app.models import Document, DocumentPage
from app.services import audit
from app.services.cache import bump_document_audience
from app.services.events import emit_to_all
from app.services.extraction import ExtractionError, extract_pages
from app.services.notifications import DOCUMENT_PROCESSED, get_event_bus
from app.services.storage import get_storage
from app.tasks.celery_app import celery_app

logger = logging.getLogger(__name__)

# Storage or database connection problems, which may go away by themselves.
TRANSIENT_ERRORS = (
    BotoCoreError,
    ClientError,
    OperationalError,
    InterfaceError,
    PoolTimeoutError,
    ConnectionError,
    TimeoutError,
)


# ignore_result: the outcome is saved on the document, so Redis needn't store it.
@celery_app.task(
    bind=True, name="process_document", max_retries=3, ignore_result=True
)
def process_document(self, document_id: str) -> None:
    """Extract the document's text and save it as pages."""
    try:
        extract_and_save(uuid.UUID(document_id))
    except ExtractionError as exc:
        logger.warning("Document %s: extraction failed: %s", document_id, exc)
        mark_failed(document_id, str(exc))
    except SoftTimeLimitExceeded:
        logger.warning("Document %s: took too long", document_id)
        mark_failed(document_id, "Processing took too long")
    except TRANSIENT_ERRORS as exc:
        if self.request.retries >= self.max_retries:
            logger.exception("Document %s: giving up after retries", document_id)
            mark_failed(document_id, "Storage or database unavailable")
            return
        delay = 5 * 5**self.request.retries  # 5, 25, 125 seconds
        logger.warning(
            "Document %s: %s, retrying in %s seconds",
            document_id, type(exc).__name__, delay,
        )
        raise self.retry(exc=exc, countdown=delay)
    except Exception:
        # A bug: don't leave the document in "processing" forever.
        logger.exception("Document %s: unexpected error", document_id)
        mark_failed(document_id, "Unexpected processing error")
        raise


def extract_and_save(document_id: uuid.UUID) -> None:
    with SessionLocal() as db:
        document = db.get(Document, document_id)
        if document is None:
            logger.info("Document %s: not found, skipping", document_id)
            return
        if document.status == "ready":
            logger.info("Document %s: already processed, skipping", document_id)
            return
        key, content_type = document.storage_key, document.content_type
    # The session is closed here, to not hold a connection during the slow part.

    logger.info("Document %s: downloading", document_id)
    data = get_storage().download(key)

    logger.info("Document %s: extracting text", document_id)
    pages = extract_pages(data, content_type)

    logger.info("Document %s: saving %s pages", document_id, len(pages))
    with SessionLocal() as db:
        # Lock the row, in case another worker is processing the same document.
        document = db.get(Document, document_id, with_for_update=True)
        if document is None or document.status == "ready":
            logger.info("Document %s: deleted or already processed", document_id)
            return
        db.execute(delete(DocumentPage).where(DocumentPage.document_id == document_id))
        db.add_all(
            DocumentPage(document_id=document_id, page_number=number, content=content)
            for number, content in enumerate(pages, start=1)
            if content
        )
        document.page_count = len(pages)
        document.status = "ready"
        document.error_message = None
        commit_final_status(db, document)  # everything above is one transaction
    logger.info("Document %s: ready", document_id)


def mark_failed(document_id: str, message: str) -> None:
    with SessionLocal() as db:
        document = db.get(Document, uuid.UUID(document_id), with_for_update=True)
        # If it has failed already, its owner has been notified already.
        if document is None or document.status != "processing":
            return
        document.status = "failed"
        document.error_message = message
        commit_final_status(db, document)


def commit_final_status(db: Session, document: Document) -> None:
    """Commit, then invalidate cached searches and notify everyone who has access."""
    data = {
        "document_id": str(document.id),
        "filename": document.filename,
        "status": document.status,
        "page_count": document.page_count,
        "error_message": document.error_message,
    }
    with bump_document_audience(db, get_redis(), document) as audience:
        if document.status == "ready":
            audit.record(
                db,
                Action.DOCUMENT_PROCESSED,
                document,
                details={"page_count": document.page_count},
            )
        else:
            audit.record(
                db,
                Action.DOCUMENT_FAILED,
                document,
                details={"reason": document.error_message},
            )
        db.commit()
    emit_to_all(db, get_event_bus(), audience, DOCUMENT_PROCESSED, data)
