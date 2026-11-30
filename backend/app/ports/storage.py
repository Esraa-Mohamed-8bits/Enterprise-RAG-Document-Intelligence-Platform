from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass(frozen=True, slots=True)
class StoredObject:
    key: str
    size_bytes: int
    content_type: str


@runtime_checkable
class ObjectStorage(Protocol):
    """Blob storage for original uploads (local filesystem in dev, S3 in AWS).

    Keys are generated server-side (``{org_id}/{document_id}/v{version}/original``);
    user-supplied filenames are never used as storage paths.
    """

    async def put_file(self, key: str, path: str, content_type: str) -> StoredObject: ...

    async def get(self, key: str) -> bytes: ...

    async def delete_prefix(self, prefix: str) -> int: ...

    async def exists(self, key: str) -> bool: ...

    async def download_url(self, key: str, *, filename: str, expires_s: int) -> str | None:
        """A short-lived direct download URL, or None if the backend cannot issue one
        (the API then streams the object itself)."""
        ...
