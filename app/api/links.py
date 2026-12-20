import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status

from app.api.deps import CurrentUser, Db
from app.api.documents import (
    DOWNLOAD_URL_SECONDS,
    ForOwner,
    Inline,
    RedisClient,
    Storage,
    document_not_found,
    make_download_url,
)
from app.core.audit_actions import Action
from app.core.rate_limit import FailureLimit, rate_limit
from app.models import Document
from app.schemas.document import DownloadUrl
from app.schemas.link import LinkRead, PublicDocument
from app.services import audit
from app.services import links as link_service
from app.services.access import DocumentNotFoundError

logger = logging.getLogger(__name__)

# --- For the owner ---

router = APIRouter(prefix="/documents/{document_id}/link", tags=["links"])


@router.get("", response_model=LinkRead)
def get_link(document_access: ForOwner, db: Db):
    document, _ = document_access
    token = link_service.get_token(db, document.id)
    return LinkRead(enabled=token is not None, token=token)


@router.put("", response_model=LinkRead)
def enable_link(document_access: ForOwner, user: CurrentUser, db: Db):
    document, _ = document_access
    try:
        token = link_service.enable_link(db, document, user)
    except DocumentNotFoundError as exc:
        raise document_not_found() from exc
    return LinkRead(enabled=True, token=token)


@router.post("/regenerate", response_model=LinkRead)
def regenerate_link(document_access: ForOwner, user: CurrentUser, db: Db):
    document, _ = document_access
    try:
        token = link_service.regenerate_link(db, document, user)
    except link_service.LinkNotEnabledError as exc:
        # Don't enable it: the owner may have just disabled it in another tab.
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="The link is not enabled"
        ) from exc
    return LinkRead(enabled=True, token=token)


@router.delete("", status_code=status.HTTP_204_NO_CONTENT)
def disable_link(document_access: ForOwner, user: CurrentUser, db: Db):
    document, _ = document_access
    link_service.disable_link(db, document, user)


# --- For everyone. RequestMiddleware adds "Cache-Control: no-store". ---

public_router = APIRouter(
    prefix="/public/links/{token}",
    tags=["public links"],
    dependencies=[
        Depends(
            rate_limit(
                "public_link",
                "PUBLIC_LINK_RATE_LIMIT",
                per_user=False,
                local_fallback=True,
            )
        )
    ],
)

failure_limit = FailureLimit("public_link_failure", "PUBLIC_LINK_FAILURE_LIMIT")


def get_linked_document(
    token: str, request: Request, db: Db, redis: RedisClient
) -> Document:
    # Before looking: otherwise someone over the limit could still guess a valid token.
    failure_limit.check(request, redis)
    document = link_service.get_document_by_token(db, token)
    if document is None:
        logger.info("Public link access", extra={"result": "not_found"})
        failure_limit.count_failure(request, redis)
        # The same as for a path without a route, like a token with a slash in it.
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")
    logger.info(
        "Public link access", extra={"result": "ok", "document_id": str(document.id)}
    )
    return document


LinkedDocument = Annotated[Document, Depends(get_linked_document)]


@public_router.get("", response_model=PublicDocument)
def get_public_document(document: LinkedDocument):
    return PublicDocument.model_validate(document)


@public_router.get("/download", response_model=DownloadUrl)
def download_public_document(
    document: LinkedDocument, db: Db, storage: Storage, inline: Inline = False
):
    url = make_download_url(storage, document, inline)
    # Deliberately nothing about who it was.
    audit.record(db, Action.LINK_VIEWED if inline else Action.LINK_DOWNLOADED, document)
    db.commit()
    return DownloadUrl(url=url, expires_in=DOWNLOAD_URL_SECONDS)
