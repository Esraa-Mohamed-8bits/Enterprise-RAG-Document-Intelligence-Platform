from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any, Protocol, runtime_checkable

from app.domain.retrieval import AccessScope, Chunk, MetadataFilter, ScoredChunk, SparseVector


@runtime_checkable
class VectorIndex(Protocol):
    """Chunk index supporting dense and sparse (BM25) search.

    Security contract: every search method takes a mandatory :class:`AccessScope`
    and MUST apply it as a server-side filter; ``MetadataFilter`` can only narrow
    the result set further. Adapters must never expose an unscoped search.

    Point ids equal chunk ids, which are deterministic per
    (document, version, chunk index), so upserts are idempotent.
    """

    async def ensure_ready(self) -> None: ...

    async def upsert(
        self,
        chunks: Sequence[Chunk],
        dense_vectors: Sequence[Sequence[float]],
        sparse_vectors: Sequence[SparseVector],
    ) -> None: ...

    async def delete_document(
        self,
        org_id: uuid.UUID,
        document_id: uuid.UUID,
        *,
        below_version: int | None = None,
        version: int | None = None,
    ) -> None:
        """Delete a document's points.

        All of them by default; only versions < ``below_version``; or exactly ``version``.
        """
        ...

    async def count_document(self, org_id: uuid.UUID, document_id: uuid.UUID) -> int: ...

    async def update_document_payload(
        self, org_id: uuid.UUID, document_id: uuid.UUID, fields: dict[str, Any]
    ) -> None:
        """Update filterable fields (restricted, collection_id, tags) on a document's points."""
        ...

    async def search_dense(
        self,
        vector: Sequence[float],
        scope: AccessScope,
        filters: MetadataFilter,
        limit: int,
    ) -> list[ScoredChunk]: ...

    async def search_sparse(
        self,
        vector: SparseVector,
        scope: AccessScope,
        filters: MetadataFilter,
        limit: int,
    ) -> list[ScoredChunk]: ...
