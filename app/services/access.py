"""Decides who may do what with a document."""

import uuid
from typing import Literal

from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from app.models import Document, DocumentShare, User

Access = Literal["view", "edit", "owner"]

# Each level includes the ones below it.
LEVELS: dict[Access, int] = {"view": 1, "edit": 2, "owner": 3}


class DocumentNotFoundError(Exception):
    """The document doesn't exist, or the user has no access to it at all."""


class InsufficientAccessError(Exception):
    """The user can see the document, but may not do this with it."""


def get_document_for_user(
    db: Session, user: User, document_id: uuid.UUID, required: Access
) -> tuple[Document, Access]:
    """Return the document and the user's access to it, or raise one of the errors."""
    row = db.execute(
        select(Document, DocumentShare.permission)
        .outerjoin(
            DocumentShare,
            and_(
                DocumentShare.document_id == Document.id,
                DocumentShare.user_id == user.id,
            ),
        )
        .where(Document.id == document_id)
    ).one_or_none()
    if row is None:
        raise DocumentNotFoundError

    document, permission = row
    access = "owner" if document.owner_id == user.id else permission
    if access is None:
        raise DocumentNotFoundError
    if LEVELS[access] < LEVELS[required]:
        raise InsufficientAccessError
    return document, access
