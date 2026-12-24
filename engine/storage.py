"""Object storage for raw emails and attachments, over the S3 API (SeaweedFS locally)."""

import io
from datetime import timedelta
from functools import lru_cache
from urllib.parse import quote

from minio import Minio

from engine.config import get_settings


@lru_cache
def _client() -> Minio:
    settings = get_settings()
    client = Minio(  # the MinIO SDK speaks plain S3, so it works with any S3 service
        settings.s3_endpoint,
        access_key=settings.s3_access_key,
        secret_key=settings.s3_secret_key,
        secure=settings.s3_secure,
    )
    if not client.bucket_exists(settings.s3_bucket):
        client.make_bucket(settings.s3_bucket)
    return client


def put(key: str, data: bytes, content_type: str = "application/octet-stream") -> None:
    _client().put_object(
        get_settings().s3_bucket, key, io.BytesIO(data), len(data), content_type=content_type
    )


def get(key: str) -> bytes:
    response = _client().get_object(get_settings().s3_bucket, key)
    try:
        return response.read()
    finally:
        response.close()
        response.release_conn()


def download_url(key: str, filename: str | None) -> str:
    """A short-lived link, so clients download straight from storage, not through the API."""
    headers = {}
    if filename:
        headers["response-content-disposition"] = f"attachment; filename*=UTF-8''{quote(filename)}"
    return _client().presigned_get_object(
        get_settings().s3_bucket, key, expires=timedelta(minutes=15), response_headers=headers,
    )
