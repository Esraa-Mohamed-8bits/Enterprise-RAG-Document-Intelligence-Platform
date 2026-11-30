"""Qdrant implementation of the VectorIndex port.

This module is the ONLY place allowed to talk to Qdrant. Every search goes through
:func:`build_filter`, which always applies the caller's AccessScope.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Sequence
from typing import Any

from qdrant_client import AsyncQdrantClient, models

from app.domain.retrieval import (
    AccessScope,
    Chunk,
    MetadataFilter,
    RetrieverKind,
    ScoredChunk,
    SparseVector,
)

DENSE = "dense"
SPARSE = "bm25"
UPSERT_BATCH = 256

_KEYWORD_FIELDS = ("workspace_id", "document_id", "collection_id", "mime_type", "tags")


def collection_name(prefix: str, embedding_model: str) -> str:
    """One collection per embedding model, so vector spaces are never mixed."""
    slug = re.sub(r"[^a-z0-9]+", "_", embedding_model.lower()).strip("_")
    return f"{prefix}__{slug}"


def _match(key: str, value: Any) -> models.FieldCondition:
    return models.FieldCondition(key=key, match=models.MatchValue(value=value))


def _any(key: str, values: Sequence[Any]) -> models.FieldCondition:
    return models.FieldCondition(key=key, match=models.MatchAny(any=list(values)))


def build_filter(scope: AccessScope, filters: MetadataFilter) -> models.Filter:
    """Visible iff org matches AND workspace ∈ scope AND (not restricted OR granted).

    User filters are appended to ``must`` and can therefore only narrow the result.
    """
    visibility: list[models.Condition] = [_match("restricted", False)]
    if scope.restricted_document_ids:
        visibility.append(
            _any("document_id", sorted(str(d) for d in scope.restricted_document_ids))
        )

    must: list[models.Condition] = [
        _match("org_id", str(scope.org_id)),
        _any("workspace_id", sorted(str(w) for w in scope.workspace_ids)),
        models.Filter(should=visibility),
    ]
    if filters.collection_ids:
        must.append(_any("collection_id", sorted(str(c) for c in filters.collection_ids)))
    if filters.document_ids:
        must.append(_any("document_id", sorted(str(d) for d in filters.document_ids)))
    if filters.mime_types:
        must.append(_any("mime_type", sorted(filters.mime_types)))
    if filters.tags:
        must.append(_any("tags", sorted(filters.tags)))
    return models.Filter(must=must)


def _document_filter(org_id: uuid.UUID, document_id: uuid.UUID) -> list[models.Condition]:
    return [_match("org_id", str(org_id)), _match("document_id", str(document_id))]


def _payload(chunk: Chunk) -> dict[str, Any]:
    return {
        "org_id": str(chunk.org_id),
        "workspace_id": str(chunk.workspace_id),
        "document_id": str(chunk.document_id),
        "document_version": chunk.document_version,
        "chunk_index": chunk.chunk_index,
        "collection_id": str(chunk.collection_id) if chunk.collection_id else None,
        "restricted": chunk.restricted,
        "mime_type": chunk.mime_type,
        "tags": list(chunk.tags),
        "page_start": chunk.page_start,
        "page_end": chunk.page_end,
    }


def _to_scored(point: models.ScoredPoint, kind: RetrieverKind, rank: int) -> ScoredChunk:
    p = point.payload or {}
    chunk = Chunk(
        chunk_id=uuid.UUID(str(point.id)),
        document_id=uuid.UUID(p["document_id"]),
        document_version=int(p["document_version"]),
        org_id=uuid.UUID(p["org_id"]),
        workspace_id=uuid.UUID(p["workspace_id"]),
        restricted=bool(p["restricted"]),
        chunk_index=int(p["chunk_index"]),
        text="",  # chunk text lives in PostgreSQL and is hydrated (and re-authorised) there
        page_start=p.get("page_start"),
        page_end=p.get("page_end"),
        collection_id=uuid.UUID(p["collection_id"]) if p.get("collection_id") else None,
        mime_type=p.get("mime_type"),
        tags=tuple(p.get("tags") or ()),
    )
    return ScoredChunk(chunk=chunk, score=float(point.score), retriever=kind, rank=rank)


class QdrantVectorIndex:
    def __init__(
        self,
        client: AsyncQdrantClient,
        *,
        collection: str,
        dense_dimension: int | None,
    ) -> None:
        self._client = client
        self.collection = collection
        self._dimension = dense_dimension

    async def ensure_ready(self) -> None:
        if await self._client.collection_exists(self.collection):
            info = await self._client.get_collection(self.collection)
            vectors = info.config.params.vectors
            size = vectors[DENSE].size if isinstance(vectors, dict) else None
            if self._dimension is not None and size != self._dimension:
                raise RuntimeError(
                    f"Collection {self.collection} has dimension {size}, "
                    f"but the embedding model produces {self._dimension}"
                )
            return
        if self._dimension is None:
            raise RuntimeError("dense_dimension is required to create the collection")
        await self._client.create_collection(
            self.collection,
            vectors_config={
                DENSE: models.VectorParams(size=self._dimension, distance=models.Distance.COSINE)
            },
            sparse_vectors_config={SPARSE: models.SparseVectorParams(modifier=models.Modifier.IDF)},
        )
        await self._client.create_payload_index(
            self.collection,
            "org_id",
            field_schema=models.KeywordIndexParams(
                type=models.KeywordIndexType.KEYWORD, is_tenant=True
            ),
        )
        for field in _KEYWORD_FIELDS:
            await self._client.create_payload_index(
                self.collection, field, field_schema=models.PayloadSchemaType.KEYWORD
            )
        await self._client.create_payload_index(
            self.collection, "restricted", field_schema=models.PayloadSchemaType.BOOL
        )
        await self._client.create_payload_index(
            self.collection, "document_version", field_schema=models.PayloadSchemaType.INTEGER
        )

    async def upsert(
        self,
        chunks: Sequence[Chunk],
        dense_vectors: Sequence[Sequence[float]],
        sparse_vectors: Sequence[SparseVector],
    ) -> None:
        if not (len(chunks) == len(dense_vectors) == len(sparse_vectors)):
            raise ValueError("chunks and vectors must have the same length")
        points = [
            models.PointStruct(
                id=str(chunk.chunk_id),
                vector={
                    DENSE: list(dense),
                    SPARSE: models.SparseVector(
                        indices=list(sparse.indices), values=list(sparse.values)
                    ),
                },
                payload=_payload(chunk),
            )
            for chunk, dense, sparse in zip(chunks, dense_vectors, sparse_vectors, strict=True)
        ]
        for i in range(0, len(points), UPSERT_BATCH):
            await self._client.upsert(
                self.collection, points=points[i : i + UPSERT_BATCH], wait=True
            )

    async def delete_document(
        self,
        org_id: uuid.UUID,
        document_id: uuid.UUID,
        *,
        below_version: int | None = None,
        version: int | None = None,
    ) -> None:
        must = _document_filter(org_id, document_id)
        if version is not None:
            must.append(_match("document_version", version))
        if below_version is not None:
            must.append(
                models.FieldCondition(key="document_version", range=models.Range(lt=below_version))
            )
        await self._client.delete(
            self.collection,
            points_selector=models.FilterSelector(filter=models.Filter(must=must)),
            wait=True,
        )

    async def count_document(self, org_id: uuid.UUID, document_id: uuid.UUID) -> int:
        result = await self._client.count(
            self.collection,
            count_filter=models.Filter(must=_document_filter(org_id, document_id)),
            exact=True,
        )
        return int(result.count)

    async def update_document_payload(
        self, org_id: uuid.UUID, document_id: uuid.UUID, fields: dict[str, Any]
    ) -> None:
        allowed = {"restricted", "collection_id", "tags"}
        if not set(fields) <= allowed:
            raise ValueError(f"Only {sorted(allowed)} can be updated")
        payload = {
            k: (str(v) if isinstance(v, uuid.UUID) else list(v) if isinstance(v, tuple) else v)
            for k, v in fields.items()
        }
        await self._client.set_payload(
            self.collection,
            payload=payload,
            points=models.Filter(must=_document_filter(org_id, document_id)),
            wait=True,
        )

    async def search_dense(
        self, vector: Sequence[float], scope: AccessScope, filters: MetadataFilter, limit: int
    ) -> list[ScoredChunk]:
        response = await self._client.query_points(
            self.collection,
            query=list(vector),
            using=DENSE,
            query_filter=build_filter(scope, filters),
            limit=limit,
            with_payload=True,
        )
        return [_to_scored(p, RetrieverKind.DENSE, i + 1) for i, p in enumerate(response.points)]

    async def search_sparse(
        self, vector: SparseVector, scope: AccessScope, filters: MetadataFilter, limit: int
    ) -> list[ScoredChunk]:
        if not vector.indices:
            return []
        response = await self._client.query_points(
            self.collection,
            query=models.SparseVector(indices=list(vector.indices), values=list(vector.values)),
            using=SPARSE,
            query_filter=build_filter(scope, filters),
            limit=limit,
            with_payload=True,
        )
        return [
            _to_scored(p, RetrieverKind.SPARSE_BM25, i + 1) for i, p in enumerate(response.points)
        ]
