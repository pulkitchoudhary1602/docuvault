import uuid
from collections.abc import Callable
from typing import Annotated

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    Response,
    UploadFile,
    status,
)
from redis import Redis
from sqlalchemy.orm import Session

from app.api.deps import CurrentUser, Db, Limit, Offset
from app.core.audit_actions import Action
from app.core.config import settings
from app.core.rate_limit import rate_limit
from app.core.redis import get_redis
from app.models import Document, User
from app.schemas.document import (
    DocumentList,
    DocumentRead,
    DocumentUpdate,
    DownloadUrl,
    SharedDocumentList,
    SharedDocumentRead,
)
from app.schemas.share import ShareCreate, ShareRead
from app.services import audit
from app.services import documents as document_service
from app.services import shares as share_service
from app.services.access import (
    Access,
    DocumentNotFoundError,
    InsufficientAccessError,
    get_document_for_user,
)
from app.services.cache import bump_search_version
from app.services.notifications import EventBus, get_event_bus
from app.services.storage import INLINE_CONTENT_TYPES, StorageService, get_storage

DOWNLOAD_URL_SECONDS = 300

router = APIRouter(prefix="/documents", tags=["documents"])

Bus = Annotated[EventBus, Depends(get_event_bus)]
RedisClient = Annotated[Redis, Depends(get_redis)]
Storage = Annotated[StorageService, Depends(get_storage)]

# A document, and the current user's access to it
DocumentAccess = tuple[Document, Access]


def load_document(
    db: Session, user: User, document_id: uuid.UUID, required: Access
) -> DocumentAccess:
    """Call get_document_for_user, and turn its errors into HTTP responses."""
    try:
        return get_document_for_user(db, user, document_id, required)
    except DocumentNotFoundError as exc:
        # Also for other people's documents, so nobody can find out which ids exist.
        raise document_not_found() from exc
    except InsufficientAccessError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You don't have permission to do this",
        ) from exc


def document_not_found() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND, detail="Document not found"
    )


def require_access(required: Access) -> Callable[..., DocumentAccess]:
    """Make a dependency that loads the document in the URL and checks access."""

    def dependency(document_id: uuid.UUID, user: CurrentUser, db: Db) -> DocumentAccess:
        return load_document(db, user, document_id, required)

    return dependency


ForView = Annotated[DocumentAccess, Depends(require_access("view"))]
ForEdit = Annotated[DocumentAccess, Depends(require_access("edit"))]
ForOwner = Annotated[DocumentAccess, Depends(require_access("owner"))]


@router.post(
    "",
    response_model=DocumentRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit("upload", "UPLOAD_RATE_LIMIT", per_user=True))],
)
def upload_document(
    file: UploadFile, user: CurrentUser, db: Db, storage: Storage, redis: RedisClient
):
    try:
        document = document_service.create_document(
            db,
            storage,
            owner=user,
            fileobj=file.file,
            filename=file.filename or "",
            content_type=file.content_type,
            size_bytes=file.size or 0,
        )
    except document_service.UnsupportedFileTypeError as exc:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Only .pdf, .txt and .docx files are allowed",
        ) from exc
    except document_service.WrongSignatureError as exc:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="The file's content doesn't match its type",
        ) from exc
    except document_service.EmptyFileError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="File is empty"
        ) from exc
    except document_service.FileTooLargeError as exc:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=f"File is larger than {settings.MAX_UPLOAD_MB} MB",
        ) from exc
    except document_service.StorageQuotaExceededError as exc:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=(
                f"Your documents can have {settings.USER_STORAGE_QUOTA_MB} MB in total. "
                "Delete some to make space"
            ),
        ) from exc
    # Its name can be found right away, even before the text is extracted.
    bump_search_version(redis, user.id)
    return DocumentRead.from_document(document, "owner")


@router.get("", response_model=DocumentList)
def list_documents(user: CurrentUser, db: Db, limit: Limit = 20, offset: Offset = 0):
    documents, total = document_service.list_documents(db, user.id, limit, offset)
    items = [DocumentRead.from_document(document, "owner") for document in documents]
    return DocumentList(items=items, total=total, limit=limit, offset=offset)


# Must come before "/{document_id}", which would match "shared-with-me" too.
@router.get("/shared-with-me", response_model=SharedDocumentList)
def list_shared_with_me(
    user: CurrentUser, db: Db, limit: Limit = 20, offset: Offset = 0
):
    shares, total = share_service.list_shared_with(db, user.id, limit, offset)
    items = [
        SharedDocumentRead.from_document(
            share.document, share.permission, owner_email=share.document.owner.email
        )
        for share in shares
    ]
    return SharedDocumentList(items=items, total=total, limit=limit, offset=offset)


@router.get("/{document_id}", response_model=DocumentRead)
def get_document(document_access: ForView):
    document, access = document_access
    return DocumentRead.from_document(document, access)


@router.patch("/{document_id}", response_model=DocumentRead)
def rename_document(
    data: DocumentUpdate,
    document_access: ForEdit,
    user: CurrentUser,
    db: Db,
    redis: RedisClient,
    bus: Bus,
):
    document, access = document_access
    try:
        document_service.rename_document(db, redis, bus, document, user, data.filename)
    except DocumentNotFoundError as exc:
        raise document_not_found() from exc
    except document_service.InvalidFilenameError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid filename"
        ) from exc
    return DocumentRead.from_document(document, access)


# inline=true: a link that shows the file in the browser, instead of downloading it
Inline = Annotated[
    bool, Query(description="Show the file in the browser. Only for PDF and text files")
]


def make_download_url(storage: StorageService, document: Document, inline: bool) -> str:
    """Call this only after the access checks."""
    if not inline:
        return storage.presigned_download_url(
            document.storage_key, document.filename, DOWNLOAD_URL_SECONDS
        )
    if document.content_type not in INLINE_CONTENT_TYPES:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Only PDF and text files can be viewed in the browser",
        )
    return storage.presigned_download_url(
        document.storage_key,
        document.filename,
        DOWNLOAD_URL_SECONDS,
        inline_type=document.content_type,
    )


@router.get("/{document_id}/download", response_model=DownloadUrl)
def download_document(
    document_access: ForView,
    user: CurrentUser,
    db: Db,
    storage: Storage,
    inline: Inline = False,
):
    document, _ = document_access
    url = make_download_url(storage, document, inline)
    action = Action.DOCUMENT_VIEWED if inline else Action.DOCUMENT_DOWNLOADED
    audit.record(db, action, document, actor=user)
    db.commit()
    return DownloadUrl(url=url, expires_in=DOWNLOAD_URL_SECONDS)


@router.post(
    "/{document_id}/reprocess",
    response_model=DocumentRead,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[
        Depends(rate_limit("reprocess", "REPROCESS_RATE_LIMIT", per_user=True))
    ],
)
def reprocess_document(
    document_access: ForOwner, user: CurrentUser, db: Db, redis: RedisClient, bus: Bus
):
    document, access = document_access
    try:
        document_service.reprocess_document(db, redis, bus, document, user)
    except DocumentNotFoundError as exc:
        raise document_not_found() from exc
    except document_service.DocumentNotFailedError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only failed documents can be processed again",
        ) from exc
    return DocumentRead.from_document(document, access)


@router.delete("/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_document(
    document_access: ForOwner,
    user: CurrentUser,
    db: Db,
    storage: Storage,
    redis: RedisClient,
    bus: Bus,
):
    document, _ = document_access
    try:
        document_service.delete_document(db, storage, redis, bus, document, user)
    except DocumentNotFoundError as exc:
        raise document_not_found() from exc


@router.post(
    "/{document_id}/shares",
    response_model=ShareRead,
    status_code=status.HTTP_201_CREATED,
    responses={200: {"model": ShareRead, "description": "Existing share updated"}},
    dependencies=[Depends(rate_limit("share", "SHARE_RATE_LIMIT", per_user=True))],
)
def share_document(
    data: ShareCreate,
    document_access: ForOwner,
    user: CurrentUser,
    response: Response,
    db: Db,
    redis: RedisClient,
    bus: Bus,
):
    document, _ = document_access
    try:
        share, created = share_service.share_document(
            db, redis, bus, document, user, data.email, data.permission
        )
    except share_service.UserNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="No user with that email"
        ) from exc
    except share_service.ShareWithSelfError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="You can't share a document with yourself",
        ) from exc
    except DocumentNotFoundError as exc:
        raise document_not_found() from exc
    if not created:
        response.status_code = status.HTTP_200_OK
    return ShareRead.from_share(share)


@router.get("/{document_id}/shares", response_model=list[ShareRead])
def list_shares(document_access: ForOwner, db: Db):
    document, _ = document_access
    shares = share_service.list_shares(db, document.id)
    return [ShareRead.from_share(share) for share in shares]


@router.delete(
    "/{document_id}/shares/{user_id}", status_code=status.HTTP_204_NO_CONTENT
)
def remove_share(
    document_id: uuid.UUID,
    user_id: uuid.UUID,
    user: CurrentUser,
    db: Db,
    redis: RedisClient,
    bus: Bus,
):
    # Anyone may remove their own share, but only the owner may remove others.
    required: Access = "view" if user_id == user.id else "owner"
    document, access = load_document(db, user, document_id, required)
    try:
        share_service.remove_share(
            db, redis, bus, document, user, user_id, revoked_by_owner=access == "owner"
        )
    except share_service.ShareNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Share not found"
        ) from exc
