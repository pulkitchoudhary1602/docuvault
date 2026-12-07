import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile, status
from redis import Redis
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.config import settings
from app.core.rate_limit import rate_limit
from app.core.redis import get_redis
from app.db.session import get_db
from app.models import Document, User
from app.schemas.document import DocumentList, DocumentRead, DownloadUrl
from app.services import documents as document_service
from app.services.storage import StorageService, get_storage

DOWNLOAD_URL_SECONDS = 300

router = APIRouter(prefix="/documents", tags=["documents"])

CurrentUser = Annotated[User, Depends(get_current_user)]
Db = Annotated[Session, Depends(get_db)]
RedisClient = Annotated[Redis, Depends(get_redis)]
Storage = Annotated[StorageService, Depends(get_storage)]


def get_owned_document(document_id: uuid.UUID, user: CurrentUser, db: Db) -> Document:
    # 404 for other people's documents too, so nobody can find out which ids exist.
    document = document_service.get_document(db, user.id, document_id)
    if document is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Document not found"
        )
    return document


OwnedDocument = Annotated[Document, Depends(get_owned_document)]


@router.post(
    "",
    response_model=DocumentRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit("upload", "UPLOAD_RATE_LIMIT", per_user=True))],
)
def upload_document(file: UploadFile, user: CurrentUser, db: Db, storage: Storage):
    try:
        return document_service.create_document(
            db,
            storage,
            owner_id=user.id,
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
    except document_service.EmptyFileError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="File is empty"
        ) from exc
    except document_service.FileTooLargeError as exc:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=f"File is larger than {settings.MAX_UPLOAD_MB} MB",
        ) from exc


@router.get("", response_model=DocumentList)
def list_documents(
    user: CurrentUser,
    db: Db,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    items, total = document_service.list_documents(db, user.id, limit, offset)
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@router.get("/{document_id}", response_model=DocumentRead)
def get_document(document: OwnedDocument):
    return document


@router.get("/{document_id}/download", response_model=DownloadUrl)
def download_document(document: OwnedDocument, storage: Storage):
    url = storage.presigned_download_url(
        document.storage_key, document.filename, DOWNLOAD_URL_SECONDS
    )
    return DownloadUrl(url=url, expires_in=DOWNLOAD_URL_SECONDS)


@router.delete("/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_document(
    document: OwnedDocument, db: Db, storage: Storage, redis: RedisClient
):
    document_service.delete_document(db, storage, redis, document)
