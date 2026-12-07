import logging
import time
import uuid
from datetime import datetime, timezone

from botocore.exceptions import BotoCoreError, ClientError
from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import delete
from sqlalchemy.exc import InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.orm import Session

from app.core import metrics
from app.core.audit_actions import Action
from app.core.config import settings
from app.core.redis import get_redis
from app.db.session import SessionLocal
from app.models import Document, DocumentPage
from app.services import audit
from app.services.cache import bump_document_audience
from app.services.events import emit_to_all
from app.services.extraction import ExtractionError, extract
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


UNKNOWN = "unknown"  # the method, if the failure has nothing to do with the file

# OCR has its own deadline, so let Celery wait for it.
OCR_SECONDS = settings.OCR_TOTAL_TIMEOUT_SECONDS if settings.OCR_ENABLED else 0


# ignore_result: the outcome is saved on the document, so Redis needn't store it.
@celery_app.task(
    bind=True,
    name="process_document",
    max_retries=3,
    ignore_result=True,
    soft_time_limit=settings.CELERY_TASK_SOFT_TIME_LIMIT + OCR_SECONDS,
    time_limit=settings.CELERY_TASK_TIME_LIMIT + OCR_SECONDS,
)
def process_document(self, document_id: str) -> None:
    """Extract the document's text and save it as pages."""
    start = time.perf_counter()

    def measure(method: str) -> None:
        duration = time.perf_counter() - start
        metrics.observe(metrics.DOCUMENT_DURATION, duration, method=method)

    try:
        method = extract_and_save(uuid.UUID(document_id))
        if method is not None:
            measure(method)
    except ExtractionError as exc:
        logger.warning("Document %s: extraction failed: %s", document_id, exc)
        mark_failed(document_id, str(exc), exc.method)
        measure(exc.method)
    except SoftTimeLimitExceeded:
        logger.warning("Document %s: took too long", document_id)
        mark_failed(document_id, "Processing took too long")
        measure(UNKNOWN)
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
        metrics.inc(metrics.DOCUMENT_RETRIES)
        raise self.retry(exc=exc, countdown=delay)
    except Exception:
        # A bug: don't leave the document in "processing" forever.
        logger.exception("Document %s: unexpected error", document_id)
        mark_failed(document_id, "Unexpected processing error")
        raise


def extract_and_save(document_id: uuid.UUID) -> str | None:
    """Returns how the text was obtained, or None if there was nothing to do."""
    with SessionLocal() as db:
        document = db.get(Document, document_id)
        if document is None:
            logger.info("Document %s: not found, skipping", document_id)
            return None
        if document.status == "ready":
            logger.info("Document %s: already processed, skipping", document_id)
            return None
        key, content_type = document.storage_key, document.content_type
        # The sweeper measures from here. Otherwise, the time that the document waited in
        # the queue would count too, and it could be queued again during OCR.
        document.updated_at = datetime.now(timezone.utc)
        db.commit()
    # The session is closed here, to not hold a connection during the slow part.

    logger.info("Document %s: downloading", document_id)
    data = get_storage().download(key)

    logger.info("Document %s: extracting text", document_id)
    extraction = extract(data, content_type)
    pages = extraction.pages

    logger.info("Document %s: saving %s pages", document_id, len(pages))
    with SessionLocal() as db:
        # Lock the row, in case another worker is processing the same document.
        document = db.get(Document, document_id, with_for_update=True)
        if document is None or document.status == "ready":
            logger.info("Document %s: deleted or already processed", document_id)
            return None
        db.execute(delete(DocumentPage).where(DocumentPage.document_id == document_id))
        db.add_all(
            DocumentPage(
                document_id=document_id,
                page_number=number,
                content=page.text,
                source=page.source,
            )
            for number, page in enumerate(pages, start=1)
            if page.text
        )
        document.page_count = len(pages)
        document.ocr_used = extraction.ocr_pages > 0
        document.ocr_truncated = extraction.ocr_truncated
        document.status = "ready"
        document.error_message = None
        details = {
            "page_count": len(pages),
            "method": extraction.method,
            "ocr_pages": extraction.ocr_pages,
            "truncated": extraction.ocr_truncated,
        }
        # Everything above is one transaction.
        commit_final_status(
            db, document, Action.DOCUMENT_PROCESSED, details, extraction.method
        )
    logger.info("Document %s: ready", document_id)
    return extraction.method


def mark_failed(document_id: str, message: str, method: str = UNKNOWN) -> None:
    with SessionLocal() as db:
        document = db.get(Document, uuid.UUID(document_id), with_for_update=True)
        # If it has failed already, its owner has been notified already.
        if document is None or document.status != "processing":
            return
        document.status = "failed"
        document.error_message = message
        details = {"reason": message}
        commit_final_status(db, document, Action.DOCUMENT_FAILED, details, method)


def commit_final_status(
    db: Session,
    document: Document,
    action: Action,
    details: audit.Details,
    method: str,
) -> None:
    """Commit, then invalidate cached searches and notify everyone who has access."""
    data = {
        "document_id": str(document.id),
        "filename": document.filename,
        "status": document.status,
        "page_count": document.page_count,
        "error_message": document.error_message,
    }
    with bump_document_audience(db, get_redis(), document) as audience:
        audit.record(db, action, document, details=details)
        db.commit()
    metrics.inc(metrics.DOCUMENTS_PROCESSED, outcome=data["status"], method=method)
    emit_to_all(db, get_event_bus(), audience, DOCUMENT_PROCESSED, data)
