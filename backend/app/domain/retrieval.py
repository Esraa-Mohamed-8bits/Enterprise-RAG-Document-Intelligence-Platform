"""Core retrieval domain types shared by the ingestion, retrieval and generation layers.

These are plain, immutable dataclasses with no framework dependency so that
retrievers, rerankers and evaluators can be unit-tested in isolation.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class RetrieverKind(StrEnum):
    DENSE = "dense"
    SPARSE_BM25 = "bm25"
    HYBRID = "hybrid"


@dataclass(frozen=True, slots=True)
class AccessScope:
    """The authorisation boundary for one retrieval request.

    Built by the authorisation service from PostgreSQL (the source of truth),
    never from client input. Every vector/keyword search MUST receive one; the
    index adapter translates it into a mandatory payload filter. Construction
    fails closed: an empty scope is a programming error, not "search everything".

    Semantics: a chunk is visible iff
        chunk.org_id == org_id
        AND chunk.workspace_id IN workspace_ids
        AND (chunk.acl_mode == "workspace" OR chunk.document_id IN restricted_document_ids)
    """

    org_id: uuid.UUID
    user_id: uuid.UUID
    workspace_ids: frozenset[uuid.UUID]
    restricted_document_ids: frozenset[uuid.UUID] = field(default_factory=frozenset)

    def __post_init__(self) -> None:
        if not self.workspace_ids:
            raise ValueError("AccessScope requires at least one workspace (fail closed)")

    def allows(
        self,
        *,
        org_id: uuid.UUID,
        workspace_id: uuid.UUID,
        document_id: uuid.UUID,
        restricted: bool,
    ) -> bool:
        """Python-side check used to re-verify every retrieved chunk (defence in depth)."""
        if org_id != self.org_id or workspace_id not in self.workspace_ids:
            return False
        return not restricted or document_id in self.restricted_document_ids


@dataclass(frozen=True, slots=True)
class Chunk:
    """A retrievable unit of text with provenance needed for citations."""

    chunk_id: uuid.UUID
    document_id: uuid.UUID
    document_version: int
    org_id: uuid.UUID
    workspace_id: uuid.UUID
    restricted: bool
    chunk_index: int
    text: str
    page_start: int | None = None
    page_end: int | None = None
    section_path: tuple[str, ...] = ()
    char_start: int | None = None
    char_end: int | None = None
    collection_id: uuid.UUID | None = None
    mime_type: str | None = None
    tags: tuple[str, ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class SparseVector:
    """Sparse term-weight vector (e.g. BM25 term frequencies; IDF is applied by the index)."""

    indices: tuple[int, ...]
    values: tuple[float, ...]


@dataclass(frozen=True, slots=True)
class ScoredChunk:
    chunk: Chunk
    score: float
    retriever: RetrieverKind
    rank: int


@dataclass(frozen=True, slots=True)
class MetadataFilter:
    """User-supplied narrowing filters. These can only *narrow* an AccessScope."""

    collection_ids: frozenset[uuid.UUID] = field(default_factory=frozenset)
    document_ids: frozenset[uuid.UUID] = field(default_factory=frozenset)
    mime_types: frozenset[str] = field(default_factory=frozenset)
    tags: frozenset[str] = field(default_factory=frozenset)
