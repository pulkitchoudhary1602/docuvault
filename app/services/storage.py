from functools import lru_cache
from typing import BinaryIO
from urllib.parse import quote

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from app.core.config import settings


class StorageService:
    """Stores files in an S3-compatible service (RustFS)."""

    def __init__(self) -> None:
        self.bucket = settings.S3_BUCKET
        self._bucket_ready = False
        self.client = boto3.client(
            "s3",
            endpoint_url=settings.S3_ENDPOINT_URL,
            region_name=settings.S3_REGION,
            aws_access_key_id=settings.S3_ACCESS_KEY,
            aws_secret_access_key=settings.S3_SECRET_KEY,
            # Path style: http://host/bucket/key instead of http://bucket.host/key
            config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
        )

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
        self, key: str, filename: str, expires_seconds: int = 300
    ) -> str:
        """Return a temporary link that downloads the file without logging in."""
        # filename* carries non-English characters; quote() escapes them.
        disposition = f"attachment; filename*=UTF-8''{quote(filename, safe='')}"
        return self.client.generate_presigned_url(
            "get_object",
            Params={
                "Bucket": self.bucket,
                "Key": key,
                "ResponseContentDisposition": disposition,
            },
            ExpiresIn=expires_seconds,
        )


@lru_cache
def get_storage() -> StorageService:
    """FastAPI dependency: one shared StorageService, created on first use."""
    return StorageService()
