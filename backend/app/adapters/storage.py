"""Object storage adapters: local filesystem (development) and S3 (AWS)."""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path
from typing import Any
from urllib.parse import quote

from anyio import to_thread

from app.ports.storage import StoredObject

_SAFE_KEY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9/_.-]*$")


def _validate_key(key: str) -> str:
    """Keys are generated server-side; still, refuse anything path-like."""
    if not _SAFE_KEY.fullmatch(key) or ".." in key.split("/") or "//" in key:
        raise ValueError(f"Unsafe storage key: {key!r}")
    return key


def content_disposition(filename: str) -> str:
    ascii_name = re.sub(r"[^A-Za-z0-9._ -]", "_", filename) or "download"
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename, safe='')}"


class LocalFileStorage:
    def __init__(self, root: str) -> None:
        self.root = Path(root).resolve()

    def _path(self, key: str) -> Path:
        path = (self.root / _validate_key(key)).resolve()
        if self.root not in path.parents and path != self.root:
            raise ValueError("Storage key escapes the storage root")
        return path

    async def put_file(self, key: str, path: str, content_type: str) -> StoredObject:
        target = self._path(key)

        def _copy() -> int:
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_suffix(".partial")
            shutil.copyfile(path, tmp)
            os.replace(tmp, target)  # atomic: readers never see a partial file
            return target.stat().st_size

        size = await to_thread.run_sync(_copy)
        return StoredObject(key=key, size_bytes=size, content_type=content_type)

    async def get(self, key: str) -> bytes:
        return await to_thread.run_sync(self._path(key).read_bytes)

    async def delete_prefix(self, prefix: str) -> int:
        target = self._path(prefix.rstrip("/"))

        def _delete() -> int:
            if target.is_file():
                target.unlink()
                return 1
            if not target.exists():
                return 0
            count = sum(1 for p in target.rglob("*") if p.is_file())
            shutil.rmtree(target)
            return count

        return await to_thread.run_sync(_delete)

    async def exists(self, key: str) -> bool:
        return await to_thread.run_sync(self._path(key).is_file)

    async def download_url(self, key: str, *, filename: str, expires_s: int) -> str | None:
        return None  # the API streams local files itself


class S3Storage:
    """S3 with SSE-KMS. Deletion removes all object versions (versioned buckets)."""

    def __init__(
        self, bucket: str, *, region: str | None, kms_key_id: str | None, client: Any = None
    ) -> None:
        import boto3
        from botocore.config import Config

        self.bucket = bucket
        self.kms_key_id = kms_key_id
        # SigV4 explicitly: legacy SigV2 presigned URLs are rejected by newer regions.
        self._client = client or boto3.client(
            "s3",
            region_name=region,
            config=Config(signature_version="s3v4", retries={"mode": "standard"}),
        )

    async def put_file(self, key: str, path: str, content_type: str) -> StoredObject:
        extra: dict[str, str] = {"ContentType": content_type}
        if self.kms_key_id:
            extra |= {"ServerSideEncryption": "aws:kms", "SSEKMSKeyId": self.kms_key_id}
        else:
            extra |= {"ServerSideEncryption": "AES256"}

        def _upload() -> int:
            self._client.upload_file(path, self.bucket, _validate_key(key), ExtraArgs=extra)
            return os.path.getsize(path)

        size = await to_thread.run_sync(_upload)
        return StoredObject(key=key, size_bytes=size, content_type=content_type)

    async def get(self, key: str) -> bytes:
        def _get() -> bytes:
            body = self._client.get_object(Bucket=self.bucket, Key=_validate_key(key))["Body"]
            return body.read()  # type: ignore[no-any-return]

        return await to_thread.run_sync(_get)

    async def delete_prefix(self, prefix: str) -> int:
        def _delete() -> int:
            deleted = 0
            paginator = self._client.get_paginator("list_object_versions")
            for page in paginator.paginate(Bucket=self.bucket, Prefix=_validate_key(prefix)):
                objects = [
                    {"Key": v["Key"], "VersionId": v["VersionId"]}
                    for v in page.get("Versions", []) + page.get("DeleteMarkers", [])
                ]
                for i in range(0, len(objects), 1000):
                    batch = objects[i : i + 1000]
                    self._client.delete_objects(
                        Bucket=self.bucket, Delete={"Objects": batch, "Quiet": True}
                    )
                    deleted += len(batch)
            return deleted

        return await to_thread.run_sync(_delete)

    async def exists(self, key: str) -> bool:
        from botocore.exceptions import ClientError

        def _exists() -> bool:
            try:
                self._client.head_object(Bucket=self.bucket, Key=_validate_key(key))
            except ClientError as exc:
                if exc.response.get("Error", {}).get("Code") in {"404", "NoSuchKey", "NotFound"}:
                    return False
                raise
            return True

        return await to_thread.run_sync(_exists)

    async def download_url(self, key: str, *, filename: str, expires_s: int) -> str | None:
        return await to_thread.run_sync(
            lambda: self._client.generate_presigned_url(
                "get_object",
                Params={
                    "Bucket": self.bucket,
                    "Key": _validate_key(key),
                    "ResponseContentDisposition": content_disposition(filename),
                },
                ExpiresIn=expires_s,
            )
        )
