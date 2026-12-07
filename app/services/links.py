"""Links that let anyone download a document, without an account.

A link's token is "{link_id}.{signature}". Only link_id is stored, because the signature can
be computed again with SECRET_KEY.
"""

import base64
import hashlib
import hmac
import re
import secrets
import uuid

from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.audit_actions import Action
from app.core.config import settings
from app.models import Document, DocumentLink, User
from app.services import audit
from app.services.access import DocumentNotFoundError

LINK_ID_BYTES = 16
# What the bytes look like in base64: 16 for the link_id, 32 for the signature
TOKEN = re.compile(r"([A-Za-z0-9_-]{22})\.([A-Za-z0-9_-]{43})")
# For tokens that don't look like one. No link can have this id, it's too short.
NO_LINK_ID, NO_SIGNATURE = "-", "-"


class LinkNotEnabledError(Exception):
    """The document has no link."""


def sign(link_id: str) -> str:
    # A key only for links, so that a signature made for something else is never valid here.
    secret = settings.SECRET_KEY.encode()
    key = hmac.digest(secret, b"docuvault-link-v1", hashlib.sha256)
    signature = hmac.digest(key, link_id.encode(), hashlib.sha256)
    return base64.urlsafe_b64encode(signature).rstrip(b"=").decode()


def make_token(link_id: str) -> str:
    return f"{link_id}.{sign(link_id)}"


def get_document_by_token(db: Session, token: str) -> Document | None:
    # Always do the same work, so that the time it takes doesn't say what was wrong.
    match = TOKEN.fullmatch(token)
    link_id, signature = match.groups() if match else (NO_LINK_ID, NO_SIGNATURE)
    document = db.scalar(
        select(Document)
        .join(DocumentLink, DocumentLink.document_id == Document.id)
        .where(DocumentLink.link_id == link_id)
    )
    is_valid = hmac.compare_digest(signature, sign(link_id))
    return document if is_valid else None


def get_token(db: Session, document_id: uuid.UUID) -> str | None:
    """Return the token of a document's link, or None if it isn't enabled."""
    link_id = db.scalar(
        select(DocumentLink.link_id).where(DocumentLink.document_id == document_id)
    )
    return make_token(link_id) if link_id else None


def enable_link(db: Session, document: Document, actor: User) -> str:
    """Create a link if there is none, and return its token."""
    document_id = document.id
    token = get_token(db, document_id)
    if token:
        return token
    link_id = secrets.token_urlsafe(LINK_ID_BYTES)
    db.add(DocumentLink(document_id=document_id, link_id=link_id, created_by=actor.id))
    audit.record(db, Action.LINK_ENABLED, document, actor=actor)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        # Another request just created the link, or deleted the document.
        token = get_token(db, document_id)
        if token is None:
            raise DocumentNotFoundError from exc
        return token
    return make_token(link_id)


def regenerate_link(db: Session, document: Document, actor: User) -> str:
    """Replace the link, so that the old one stops working, and return the new token."""
    link_id = secrets.token_urlsafe(LINK_ID_BYTES)
    result = db.execute(
        update(DocumentLink)
        .where(DocumentLink.document_id == document.id)
        .values(link_id=link_id)
    )
    if result.rowcount == 0:
        raise LinkNotEnabledError
    audit.record(db, Action.LINK_REGENERATED, document, actor=actor)
    db.commit()
    return make_token(link_id)


def disable_link(db: Session, document: Document, actor: User) -> None:
    result = db.execute(
        delete(DocumentLink).where(DocumentLink.document_id == document.id)
    )
    if result.rowcount > 0:
        audit.record(db, Action.LINK_DISABLED, document, actor=actor)
    db.commit()
