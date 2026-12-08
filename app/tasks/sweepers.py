"""Periodic jobs. Most pick up work that got lost, for example when Redis was down.

Each of these claims rows in a short transaction, and only then acts on them. SKIP LOCKED makes
a second sweeper pass over rows that are just being claimed, and once they are claimed
they no longer match. So no two sweepers get the same row.
"""

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from celery.exceptions import SoftTimeLimitExceeded
from kombu.exceptions import OperationalError as BrokerError
from sqlalchemy import and_, delete, or_, select
from sqlalchemy.orm import Session

from app.core import metrics
from app.core.config import settings
from app.db.session import SessionLocal
from app.models import AuditEvent, Document, WebhookDelivery, WebhookEndpoint
from app.tasks.celery_app import celery_app
from app.tasks.documents import mark_failed, process_document
from app.tasks.webhooks import deliver_webhook

logger = logging.getLogger(__name__)


@dataclass
class Claimed:
    """The ids of the claimed rows, by what should happen to them."""

    queue: list[uuid.UUID] = field(default_factory=list)
    fail: list[uuid.UUID] = field(default_factory=list)


# --- Webhook deliveries ---


@celery_app.task(name="sweep_webhook_deliveries", ignore_result=True)
def sweep_webhook_deliveries() -> None:
    """Queue pending deliveries that nobody is going to send."""
    lease = datetime.now(timezone.utc) + timedelta(
        seconds=settings.WEBHOOK_LEASE_SECONDS
    )
    with SessionLocal() as db:
        claimed = claim_deliveries(db, lease)
        db.commit()
    # The task gets the lease to prove that this delivery is meant for it. Without it,
    # it would see the future next_attempt_at and skip the delivery.
    queued = for_each(
        "Delivery",
        claimed.queue,
        lambda id: deliver_webhook.delay(str(id), lease.isoformat()),
    )
    metrics.inc(metrics.SWEEPER_REQUEUES, queued, sweeper="webhook_deliveries")
    logger.info(
        "Webhook sweeper: claimed %s, queued %s, failed %s",
        len(claimed.queue) + len(claimed.fail), queued, len(claimed.fail),
    )


def claim_deliveries(db: Session, lease: datetime) -> Claimed:
    """Claim lost deliveries until the lease ends. The caller commits."""
    now = datetime.now(timezone.utc)
    grace = timedelta(seconds=settings.WEBHOOK_PENDING_GRACE_SECONDS)
    overdue = timedelta(seconds=settings.WEBHOOK_LEASE_SECONDS)
    rows = db.execute(
        select(WebhookDelivery, WebhookEndpoint.is_active)
        # Outer, to also find deliveries without an endpoint
        .outerjoin(WebhookEndpoint, WebhookEndpoint.id == WebhookDelivery.endpoint_id)
        .where(
            WebhookDelivery.status == "pending",
            or_(
                and_(
                    WebhookDelivery.next_attempt_at.is_(None),
                    WebhookDelivery.created_at < now - grace,
                ),
                WebhookDelivery.next_attempt_at < now - overdue,
            ),
        )
        .order_by(WebhookDelivery.created_at)
        .limit(settings.SWEEPER_BATCH_SIZE)
        .with_for_update(of=WebhookDelivery, skip_locked=True)
    ).all()

    claimed = Claimed()
    for delivery, endpoint_is_active in rows:
        if not endpoint_is_active:
            fail_delivery(delivery, "endpoint inactive")
            claimed.fail.append(delivery.id)
        elif delivery.attempt_count >= settings.WEBHOOK_MAX_ATTEMPTS:
            fail_delivery(delivery, "attempt limit reached")
            claimed.fail.append(delivery.id)
        else:
            delivery.next_attempt_at = lease
            claimed.queue.append(delivery.id)
    return claimed


def fail_delivery(delivery: WebhookDelivery, error: str) -> None:
    delivery.status = "failed"
    delivery.last_error = error
    delivery.next_attempt_at = None


# --- Documents ---


@celery_app.task(name="sweep_stuck_documents", ignore_result=True)
def sweep_stuck_documents() -> None:
    """Process documents again that have been "processing" for too long, or give up."""
    with SessionLocal() as db:
        claimed = claim_documents(db)
        db.commit()
    # Failing comes first: it doesn't need the task queue.
    failed = for_each(
        "Document", claimed.fail, lambda id: mark_failed(str(id), "processing timed out")
    )
    queued = for_each(
        "Document", claimed.queue, lambda id: process_document.delay(str(id))
    )
    metrics.inc(metrics.SWEEPER_REQUEUES, queued, sweeper="stuck_documents")
    logger.info(
        "Document sweeper: claimed %s, queued %s, failed %s",
        len(claimed.queue) + len(claimed.fail), queued, failed,
    )


def claim_documents(db: Session) -> Claimed:
    """Claim stuck documents, and those whose task got lost. The caller commits.

    Afterwards they look like new ones, which wait for a worker.
    """
    now = datetime.now(timezone.utc)
    stuck = timedelta(seconds=settings.DOCUMENT_STUCK_SECONDS)
    wait = timedelta(seconds=settings.DOCUMENT_QUEUE_WAIT_SECONDS)
    documents = db.scalars(
        select(Document)
        .where(
            Document.status == "processing",
            or_(
                Document.started_at < now - stuck,
                # The queue may just be long, so be patient.
                and_(Document.started_at.is_(None), Document.updated_at < now - wait),
            ),
        )
        .order_by(Document.updated_at)
        .limit(settings.SWEEPER_BATCH_SIZE)
        .with_for_update(skip_locked=True)
    ).all()

    fail_before = now - timedelta(seconds=settings.DOCUMENT_FAIL_AFTER_SECONDS)
    claimed = Claimed()
    for document in documents:
        # Not for waiting ones: they haven't had a chance yet.
        too_old = document.started_at is not None and document.created_at <= fail_before
        document.started_at = None
        document.updated_at = now
        if document.requeue_count < settings.DOCUMENT_MAX_REQUEUES and not too_old:
            document.requeue_count += 1
            claimed.queue.append(document.id)
        else:
            claimed.fail.append(document.id)
    return claimed


# --- Old rows ---

MAX_DELETE_BATCHES = 50  # per run, so that it ends before the next one


@celery_app.task(name="sweep_audit_events", ignore_result=True)
def sweep_audit_events() -> None:
    """Delete audit events that are older than AUDIT_RETENTION_DAYS."""
    delete_old("Audit", settings.AUDIT_RETENTION_DAYS, delete_audit_events)


@celery_app.task(name="sweep_old_webhook_deliveries", ignore_result=True)
def sweep_old_webhook_deliveries() -> None:
    """Delete deliveries that are older than WEBHOOK_DELIVERY_RETENTION_DAYS."""
    days = settings.WEBHOOK_DELIVERY_RETENTION_DAYS
    delete_old("Old webhook delivery", days, delete_webhook_deliveries)


def delete_old(
    name: str, days: int, delete_batch: Callable[[Session, datetime], int]
) -> None:
    """Delete rows that are older than this, in batches. 0 days keeps them forever."""
    if days == 0:
        return
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    total = 0
    for _ in range(MAX_DELETE_BATCHES):
        with SessionLocal() as db:
            count = delete_batch(db, cutoff)
            db.commit()
        total += count
        if count < settings.SWEEPER_BATCH_SIZE:
            break
    if total:
        logger.info("%s sweeper: deleted %s", name, total)


def delete_audit_events(db: Session, cutoff: datetime) -> int:
    """Delete one batch. The caller commits.

    There's nothing to do after the commit, so locking the rows is claim enough.
    """
    ids = db.scalars(
        select(AuditEvent.id)
        .where(AuditEvent.created_at < cutoff)
        .order_by(AuditEvent.created_at)
        .limit(settings.SWEEPER_BATCH_SIZE)
        .with_for_update(skip_locked=True)
    ).all()
    db.execute(delete(AuditEvent).where(AuditEvent.id.in_(ids)))
    return len(ids)


def delete_webhook_deliveries(db: Session, cutoff: datetime) -> int:
    """Like delete_audit_events."""
    ids = db.scalars(
        select(WebhookDelivery.id)
        .where(
            WebhookDelivery.created_at < cutoff,
            WebhookDelivery.status != "pending",  # for example, just being sent again
        )
        .order_by(WebhookDelivery.created_at)
        .limit(settings.SWEEPER_BATCH_SIZE)
        .with_for_update(skip_locked=True)
    ).all()
    db.execute(delete(WebhookDelivery).where(WebhookDelivery.id.in_(ids)))
    return len(ids)


def for_each(
    kind: str, ids: list[uuid.UUID], action: Callable[[uuid.UUID], object]
) -> int:
    """Run the action for each id, even if some fail. Returns how many worked.

    If one fails, the row becomes due again later, because it was claimed only for a while.
    """
    count = 0
    for id in ids:
        try:
            action(id)
            count += 1
        except SoftTimeLimitExceeded:
            raise
        except BrokerError as exc:
            logger.error("Sweeper: the task queue is down, stopping: %s", exc)
            break  # the rest would fail too, after a long wait each
        except Exception:
            logger.exception("Sweeper: %s %s failed, continuing", kind, id)
    return count
