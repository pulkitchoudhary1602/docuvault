"""The audit log: who did what with a document."""

import logging
import uuid
from collections.abc import Callable, Sequence
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import Session

from app.core import metrics
from app.core.audit_actions import Action
from app.core.logging import get_request_id
from app.models import AuditEvent, Document, User

logger = logging.getLogger(__name__)

MAX_DETAIL_LENGTH = 500

Details = dict[str, str | int | None]


def record(
    db: Session,
    action: Action,
    document: Document,
    *,
    actor: User | None = None,
    target_email: str | None = None,
    details: Details | Callable[[], Details] | None = None,
) -> None:
    """Add an event to the current transaction. The caller commits it with the change.

    So either both are saved or neither is.
    """
    db.add(
        AuditEvent(
            owner_id=document.owner_id,
            actor_user_id=actor.id if actor else None,
            actor_email=actor.email if actor else None,
            document_id=document.id,
            document_filename=document.filename,
            action=action.value,
            target_email=target_email,
            details=build_details(details),
            request_id=get_request_id(),
        )
    )
    metrics.inc(metrics.AUDIT_EVENTS, action=action.value)


def build_details(details: Details | Callable[[], Details] | None) -> dict[str, Any]:
    """Never raises: the details aren't worth failing for."""
    try:
        values = details() if callable(details) else details
        return {key: clean(value) for key, value in (values or {}).items()}
    except Exception:
        logger.exception("Could not build the details of an audit event")
        return {}


def clean(value: str | int | None) -> str | int | None:
    if value is None or isinstance(value, int):
        return value
    # Postgres can't store the character 0 in JSON.
    return str(value).replace("\x00", "")[:MAX_DETAIL_LENGTH]


def has_owned(db: Session, user_id: uuid.UUID, document_id: uuid.UUID) -> bool:
    """Whether the document is, or was before it was deleted, the user's own."""
    is_owner = exists().where(Document.id == document_id, Document.owner_id == user_id)
    was_owner = exists().where(
        AuditEvent.document_id == document_id, AuditEvent.owner_id == user_id
    )
    return bool(db.scalar(select(or_(is_owner, was_owner))))


def list_events(
    db: Session,
    owner_id: uuid.UUID,
    limit: int,
    offset: int,
    *,
    document_id: uuid.UUID | None = None,
    actions: Sequence[Action] = (),
    since: datetime | None = None,
    until: datetime | None = None,
) -> tuple[list[AuditEvent], int]:
    """Return one page of the events on the owner's documents, newest first, and the total."""
    conditions = [AuditEvent.owner_id == owner_id]
    if document_id:
        conditions.append(AuditEvent.document_id == document_id)
    if actions:
        conditions.append(AuditEvent.action.in_([action.value for action in actions]))
    # In UTC, because SQLite (in the tests) ignores time zones.
    if since:
        conditions.append(AuditEvent.created_at >= since.astimezone(timezone.utc))
    if until:
        conditions.append(AuditEvent.created_at < until.astimezone(timezone.utc))

    total = (
        db.scalar(select(func.count()).select_from(AuditEvent).where(*conditions)) or 0
    )
    events = db.scalars(
        select(AuditEvent)
        .where(*conditions)
        .order_by(AuditEvent.created_at.desc(), AuditEvent.id)
        .limit(limit)
        .offset(offset)
    )
    return list(events), total
