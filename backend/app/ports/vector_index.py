from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from app.domain.retrieval import AccessScope, Chunk, MetadataFilter, ScoredChunk


@runtime_checkable
class VectorIndex(Protocol):
    """Chunk index supporting dense and sparse (BM25) search.

    Security contract: every search method takes a mandatory :class:`AccessScope`
    and MUST apply it as a server-side filter; ``MetadataFilter`` can only narrow
    the result set further. Adapters must never expose an unscoped search.
    """

    async def upsert(
        self,
        chunks: Sequence[Chunk],
        dense_vectors: Sequence[Sequence[float]],
    ) -> None: ...

    async def delete_document(self, org_id: uuid.UUID, document_id: uuid.UUID) -> int: ...

    async def set_document_restricted(
        self, org_id: uuid.UUID, document_id: uuid.UUID, restricted: bool
    ) -> None: ...

    async def search_dense(
        self,
        vector: Sequence[float],
        scope: AccessScope,
        filters: MetadataFilter,
        limit: int,
    ) -> list[ScoredChunk]: ...

    async def search_sparse(
        self,
        query: str,
        scope: AccessScope,
        filters: MetadataFilter,
        limit: int,
    ) -> list[ScoredChunk]: ...
