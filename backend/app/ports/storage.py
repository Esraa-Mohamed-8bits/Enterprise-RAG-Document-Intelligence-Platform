from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass(frozen=True, slots=True)
class StoredObject:
    key: str
    size_bytes: int
    sha256: str
    content_type: str


@runtime_checkable
class ObjectStorage(Protocol):
    """Blob storage for original uploads (local filesystem in dev, S3 in AWS).

    Keys are generated server-side (``{org_id}/{document_id}/{version}/original``);
    user-supplied filenames are never used as storage paths.
    """

    async def put(self, key: str, data: bytes, content_type: str) -> StoredObject: ...

    async def get(self, key: str) -> bytes: ...

    async def delete(self, key: str) -> None: ...

    async def exists(self, key: str) -> bool: ...
