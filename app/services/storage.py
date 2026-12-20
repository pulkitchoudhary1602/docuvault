from functools import lru_cache
from typing import Any, BinaryIO
from urllib.parse import quote

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from app.core.config import settings

# The only types that may be shown in the browser instead of downloaded, and the
# Content-Type to show them with. None: the one stored with the file.
INLINE_CONTENT_TYPES: dict[str, str | None] = {
    "application/pdf": None,
    "text/plain": "text/plain; charset=utf-8",
}


class InlineNotAllowedError(ValueError):
    """Files of this type may only be downloaded."""


class StorageService:
    """Stores files in an S3-compatible service (RustFS)."""

    def __init__(self) -> None:
        self.bucket = settings.S3_BUCKET
        self._bucket_ready = False
        self._ping_client = None
        self.client = self._create_client()
        # Only for signing URLs. The signature includes the host, so the URL can't be
        # changed afterwards.
        self.public_client = self._create_client(
            settings.S3_PUBLIC_ENDPOINT_URL or settings.S3_ENDPOINT_URL
        )

    @staticmethod
    def _create_client(endpoint_url: str | None = None, **config: Any):
        options = {
            "connect_timeout": settings.S3_CONNECT_TIMEOUT_SECONDS,
            "read_timeout": settings.S3_READ_TIMEOUT_SECONDS,
            "retries": {"total_max_attempts": settings.S3_MAX_ATTEMPTS},
            **config,
        }
        return boto3.client(
            "s3",
            endpoint_url=endpoint_url or settings.S3_ENDPOINT_URL,
            region_name=settings.S3_REGION,
            aws_access_key_id=settings.S3_ACCESS_KEY,
            aws_secret_access_key=settings.S3_SECRET_KEY,
            # Path style: http://host/bucket/key instead of http://bucket.host/key
            config=Config(
                signature_version="s3v4", s3={"addressing_style": "path"}, **options
            ),
        )

    def ping(self) -> None:
        """Raise an error if storage can't be reached. Gives up quickly."""
        if self._ping_client is None:
            self._ping_client = self._create_client(
                connect_timeout=2, read_timeout=2, retries={"total_max_attempts": 1}
            )
        try:
            self._ping_client.head_bucket(Bucket=self.bucket)
        except ClientError as exc:
            # A missing bucket is fine: the first upload creates it.
            if exc.response["Error"]["Code"] not in ("404", "NoSuchBucket"):
                raise

    def ensure_bucket(self) -> None:
        """Create the bucket if it doesn't exist. Only checks once."""
        if self._bucket_ready:
            return
        try:
            self.client.head_bucket(Bucket=self.bucket)
        except ClientError as exc:
            if exc.response["Error"]["Code"] not in ("404", "NoSuchBucket"):
                raise
            try:
                self.client.create_bucket(Bucket=self.bucket)
            except self.client.exceptions.BucketAlreadyOwnedByYou:
                pass  # another request created it first
        self._bucket_ready = True

    def upload(self, fileobj: BinaryIO, key: str, content_type: str) -> None:
        self.ensure_bucket()
        self.client.upload_fileobj(
            fileobj, self.bucket, key, ExtraArgs={"ContentType": content_type}
        )

    def download(self, key: str) -> bytes:
        return self.client.get_object(Bucket=self.bucket, Key=key)["Body"].read()

    def delete(self, key: str) -> None:
        self.ensure_bucket()
        self.client.delete_object(Bucket=self.bucket, Key=key)

    def presigned_download_url(
        self,
        key: str,
        filename: str,
        expires_seconds: int = 300,
        inline_type: str | None = None,
    ) -> str:
        """Return a temporary link that downloads the file without logging in.

        With inline_type (the file's stored content type), the browser shows the file instead.
        Raises InlineNotAllowedError if that type isn't in INLINE_CONTENT_TYPES.
        """
        params = {"Bucket": self.bucket, "Key": key}
        if inline_type is None:
            kind = "attachment"
        else:
            if inline_type not in INLINE_CONTENT_TYPES:
                raise InlineNotAllowedError(inline_type)
            kind = "inline"
            content_type = INLINE_CONTENT_TYPES[inline_type]
            if content_type:
                params["ResponseContentType"] = content_type
        # filename* carries non-English characters; quote() escapes them.
        params["ResponseContentDisposition"] = (
            f"{kind}; filename*=UTF-8''{quote(filename, safe='')}"
        )
        return self.public_client.generate_presigned_url(
            "get_object", Params=params, ExpiresIn=expires_seconds
        )


@lru_cache
def get_storage() -> StorageService:
    """FastAPI dependency: one shared StorageService, created on first use."""
    return StorageService()
