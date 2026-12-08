import uuid

from redis import Redis
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, contains_eager, joinedload

from app.core.audit_actions import Action
from app.models import Document, DocumentShare, User
from app.services import audit
from app.services.access import DocumentNotFoundError
from app.services.auth import get_user_by_email
from app.services.cache import bump_search_version
from app.services.events import emit_event
from app.services.notifications import (
    DOCUMENT_SHARE_REVOKED,
    DOCUMENT_SHARED,
    EventBus,
)


class UserNotFoundError(Exception):
    """No user has this email."""


class ShareWithSelfError(Exception):
    """The owner tried to share a document with themselves."""


class ShareNotFoundError(Exception):
    """The document isn't shared with this user."""


def find_share(
    db: Session, document_id: uuid.UUID, user_id: uuid.UUID
) -> DocumentShare | None:
    """Also locks the share, so that two requests can't both record the same change."""
    return db.scalar(
        select(DocumentShare)
        .where(DocumentShare.document_id == document_id, DocumentShare.user_id == user_id)
        .with_for_update()
    )


def set_permission(
    db: Session,
    document: Document,
    actor: User,
    share: DocumentShare,
    email: str,
    permission: str,
) -> None:
    """Change an existing share, and record it. Doesn't commit."""
    old_permission = share.permission
    if old_permission == permission:
        return
    share.permission = permission
    audit.record(
        db,
        Action.SHARE_CHANGED,
        document,
        actor=actor,
        target_email=email,
        details={"old_permission": old_permission, "new_permission": permission},
    )


def share_document(
    db: Session,
    redis: Redis,
    bus: EventBus,
    document: Document,
    actor: User,
    email: str,
    permission: str,
) -> tuple[DocumentShare, bool]:
    """Create or update a share. Returns the share and whether it is new."""
    grantee = get_user_by_email(db, email)
    if grantee is None:
        raise UserNotFoundError
    if grantee.id == document.owner_id:
        raise ShareWithSelfError
    document_id, grantee_id, email = document.id, grantee.id, grantee.email
    event_data = {
        "document_id": str(document_id),
        "filename": document.filename,
        "permission": permission,
        "shared_by": document.owner.email,
    }

    share = find_share(db, document_id, grantee_id)
    if share is not None and share.permission == permission:
        return share, False  # nothing changes, so nobody is told
    created = share is None
    if share is None:
        share = DocumentShare(
            document_id=document_id, user_id=grantee_id, permission=permission
        )
        db.add(share)
        audit.record(
            db,
            Action.SHARE_ADDED,
            document,
            actor=actor,
            target_email=email,
            details={"permission": permission},
        )
    else:
        set_permission(db, document, actor, share, email, permission)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        # Another request just created the same share, or deleted the document.
        share = find_share(db, document_id, grantee_id)
        if share is None:
            raise DocumentNotFoundError from exc
        if share.permission == permission:
            return share, False
        created = False
        set_permission(db, document, actor, share, email, permission)
        db.commit()
    db.refresh(share)
    bump_search_version(redis, grantee_id)
    emit_event(db, bus, grantee_id, DOCUMENT_SHARED, event_data)
    return share, created


def list_shares(db: Session, document_id: uuid.UUID) -> list[DocumentShare]:
    return list(
        db.scalars(
            select(DocumentShare)
            .where(DocumentShare.document_id == document_id)
            .options(joinedload(DocumentShare.user))
            .order_by(DocumentShare.created_at, DocumentShare.id)
        )
    )


def remove_share(
    db: Session,
    redis: Redis,
    bus: EventBus,
    document: Document,
    actor: User,
    user_id: uuid.UUID,
    *,
    revoked_by_owner: bool,
) -> None:
    share = find_share(db, document.id, user_id)
    if share is None:
        raise ShareNotFoundError
    event_data = {"document_id": str(document.id), "filename": document.filename}
    audit.record(
        db,
        Action.SHARE_REMOVED if revoked_by_owner else Action.SHARE_LEFT,
        document,
        actor=actor,
        target_email=share.user.email,
    )
    db.delete(share)
    db.commit()
    bump_search_version(redis, user_id)
    if revoked_by_owner:  # not when users remove their own share
        emit_event(db, bus, user_id, DOCUMENT_SHARE_REVOKED, event_data)


def list_shared_with(
    db: Session, user_id: uuid.UUID, limit: int, offset: int
) -> tuple[list[DocumentShare], int]:
    """Return one page of the shares a user received, newest first, and the total.

    Each share has its document, and the document its owner, already loaded.
    """
    received = DocumentShare.user_id == user_id
    total = db.scalar(select(func.count()).select_from(DocumentShare).where(received)) or 0
    shares = db.scalars(
        select(DocumentShare)
        .join(DocumentShare.document)
        .join(Document.owner)
        .options(contains_eager(DocumentShare.document).contains_eager(Document.owner))
        .where(received)
        .order_by(DocumentShare.created_at.desc(), DocumentShare.id)
        .limit(limit)
        .offset(offset)
    )
    return list(shares), total
