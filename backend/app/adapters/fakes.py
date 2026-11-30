"""Deterministic in-process adapters for tests and offline development.

``InMemoryVectorIndex`` implements the same AccessScope semantics as the Qdrant
adapter (via ``AccessScope.allows``) so isolation tests are meaningful.
"""

from __future__ import annotations

import hashlib
import math
import re
import uuid
from collections import Counter
from collections.abc import Sequence
from dataclasses import replace
from typing import Any

from app.domain.retrieval import (
    AccessScope,
    Chunk,
    MetadataFilter,
    RetrieverKind,
    ScoredChunk,
    SparseVector,
)

_TOKEN = re.compile(r"\w+", re.UNICODE)


def _tokens(text: str) -> list[str]:
    return [t.lower() for t in _TOKEN.findall(text)]


def _hash(token: str) -> int:
    return int.from_bytes(hashlib.blake2b(token.encode(), digest_size=4).digest(), "big")


class WhitespaceTokenCounter:
    """Approximates a word-piece tokenizer: words and punctuation marks count as tokens."""

    _PIECE = re.compile(r"\w+|[^\w\s]")

    def count(self, text: str) -> int:
        return len(self._PIECE.findall(text))


class HashEmbedding:
    """Bag-of-words hashed into a fixed-size, L2-normalised vector (no model download)."""

    def __init__(self, dimension: int = 64, model_id: str = "fake/hash-embedding") -> None:
        self._dimension = dimension
        self._model_id = model_id

    @property
    def model_id(self) -> str:
        return self._model_id

    @property
    def dimension(self) -> int:
        return self._dimension

    def _embed(self, text: str) -> list[float]:
        vector = [0.0] * self._dimension
        for token in _tokens(text):
            h = _hash(token)
            vector[h % self._dimension] += 1.0 if (h >> 16) % 2 == 0 else -1.0
        norm = math.sqrt(sum(v * v for v in vector)) or 1.0
        return [v / norm for v in vector]

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._embed(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._embed(text)


class TermFrequencySparse:
    model_id = "fake/term-frequency"

    def _encode(self, text: str) -> SparseVector:
        counts = Counter(_hash(t) for t in _tokens(text))
        items = sorted(counts.items())
        return SparseVector(tuple(i for i, _ in items), tuple(float(c) for _, c in items))

    def encode_documents(self, texts: Sequence[str]) -> list[SparseVector]:
        return [self._encode(t) for t in texts]

    def encode_query(self, text: str) -> SparseVector:
        return self._encode(text)


class InMemoryVectorIndex:
    """Like the Qdrant adapter, search results carry no text (hydrated from PostgreSQL)."""

    def __init__(self) -> None:
        self.points: dict[uuid.UUID, tuple[Chunk, list[float], SparseVector]] = {}
        self.fail_next_upsert: Exception | None = None  # crash injection for recovery tests

    async def ensure_ready(self) -> None:
        return None

    async def upsert(
        self,
        chunks: Sequence[Chunk],
        dense_vectors: Sequence[Sequence[float]],
        sparse_vectors: Sequence[SparseVector],
    ) -> None:
        if self.fail_next_upsert is not None:
            error, self.fail_next_upsert = self.fail_next_upsert, None
            raise error
        for chunk, dense, sparse in zip(chunks, dense_vectors, sparse_vectors, strict=True):
            self.points[chunk.chunk_id] = (chunk, list(dense), sparse)

    async def delete_document(
        self,
        org_id: uuid.UUID,
        document_id: uuid.UUID,
        *,
        below_version: int | None = None,
        version: int | None = None,
    ) -> None:
        for pid, (chunk, _, _) in list(self.points.items()):
            if chunk.org_id != org_id or chunk.document_id != document_id:
                continue
            if version is not None and chunk.document_version != version:
                continue
            if below_version is not None and chunk.document_version >= below_version:
                continue
            del self.points[pid]

    async def count_document(self, org_id: uuid.UUID, document_id: uuid.UUID) -> int:
        return sum(
            1
            for c, _, _ in self.points.values()
            if c.org_id == org_id and c.document_id == document_id
        )

    async def update_document_payload(
        self, org_id: uuid.UUID, document_id: uuid.UUID, fields: dict[str, Any]
    ) -> None:
        for pid, (chunk, dense, sparse) in list(self.points.items()):
            if chunk.org_id == org_id and chunk.document_id == document_id:
                updated = replace(
                    chunk,
                    restricted=bool(fields.get("restricted", chunk.restricted)),
                    collection_id=fields.get("collection_id", chunk.collection_id),
                    tags=tuple(fields.get("tags", chunk.tags)),
                )
                self.points[pid] = (updated, dense, sparse)

    def _visible(self, chunk: Chunk, scope: AccessScope, filters: MetadataFilter) -> bool:
        if not scope.allows(
            org_id=chunk.org_id,
            workspace_id=chunk.workspace_id,
            document_id=chunk.document_id,
            restricted=chunk.restricted,
        ):
            return False
        if filters.collection_ids and chunk.collection_id not in filters.collection_ids:
            return False
        if filters.document_ids and chunk.document_id not in filters.document_ids:
            return False
        if filters.mime_types and chunk.mime_type not in filters.mime_types:
            return False
        return not (filters.tags and not set(chunk.tags) & filters.tags)

    async def search_dense(
        self, vector: Sequence[float], scope: AccessScope, filters: MetadataFilter, limit: int
    ) -> list[ScoredChunk]:
        scored = [
            (sum(a * b for a, b in zip(vector, dense, strict=True)), chunk)
            for chunk, dense, _ in self.points.values()
            if self._visible(chunk, scope, filters)
        ]
        scored.sort(key=lambda x: (-x[0], str(x[1].chunk_id)))
        return [
            ScoredChunk(replace(chunk, text=""), score, RetrieverKind.DENSE, i + 1)
            for i, (score, chunk) in enumerate(scored[:limit])
        ]

    async def search_sparse(
        self, vector: SparseVector, scope: AccessScope, filters: MetadataFilter, limit: int
    ) -> list[ScoredChunk]:
        query = dict(zip(vector.indices, vector.values, strict=True))
        scored = []
        for chunk, _, sparse in self.points.values():
            if not self._visible(chunk, scope, filters):
                continue
            score = sum(
                query.get(i, 0.0) * v for i, v in zip(sparse.indices, sparse.values, strict=True)
            )
            if score > 0:
                scored.append((score, chunk))
        scored.sort(key=lambda x: (-x[0], str(x[1].chunk_id)))
        return [
            ScoredChunk(replace(chunk, text=""), score, RetrieverKind.SPARSE_BM25, i + 1)
            for i, (score, chunk) in enumerate(scored[:limit])
        ]
