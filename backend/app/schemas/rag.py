from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, StringConstraints

from app.domain.retrieval import MetadataFilter

Query = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
Question = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]


class FiltersIn(BaseModel):
    collection_ids: list[uuid.UUID] = Field(default_factory=list, max_length=100)
    document_ids: list[uuid.UUID] = Field(default_factory=list, max_length=100)
    mime_types: list[Annotated[str, StringConstraints(max_length=120)]] = Field(
        default_factory=list, max_length=10
    )
    tags: list[Annotated[str, StringConstraints(max_length=64)]] = Field(
        default_factory=list, max_length=20
    )

    def to_domain(self) -> MetadataFilter:
        return MetadataFilter(
            collection_ids=frozenset(self.collection_ids),
            document_ids=frozenset(self.document_ids),
            mime_types=frozenset(self.mime_types),
            tags=frozenset(t.strip().lower() for t in self.tags),
        )


class RetrievalOptions(BaseModel):
    """Per-request overrides. Everything else comes from server configuration."""

    strategy: Literal["dense", "bm25", "hybrid"] | None = None
    rerank: bool | None = None
    multi_query: int | None = Field(default=None, ge=0, le=3)
    compress: bool | None = None
    top_k: int | None = Field(default=None, ge=1, le=20)

    def overrides(self) -> dict[str, Any]:
        return {k: v for k, v in self.model_dump().items() if v is not None}


class SearchRequest(BaseModel):
    query: Query
    workspace_ids: list[uuid.UUID] | None = Field(default=None, max_length=50)
    filters: FiltersIn = Field(default_factory=FiltersIn)
    options: RetrievalOptions = Field(default_factory=RetrievalOptions)


class SearchHit(BaseModel):
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    document_title: str
    workspace_id: uuid.UUID
    page_start: int | None
    page_end: int | None
    section_path: list[str]
    excerpt: str
    score: float
    scores: dict[str, float | int | None]
    flags: list[str]


class SearchResponse(BaseModel):
    trace_id: uuid.UUID
    query: str
    search_queries: list[str]
    results: list[SearchHit]
    sufficient: bool
    reason: str | None
    timings_ms: dict[str, int]


class SearchHistoryItem(BaseModel):
    trace_id: uuid.UUID
    query: str
    result_count: int
    created_at: datetime


class ConversationCreate(BaseModel):
    workspace_id: uuid.UUID
    title: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] | None = None


class ConversationOut(BaseModel):
    id: uuid.UUID
    workspace_id: uuid.UUID
    title: str | None
    created_at: datetime
    updated_at: datetime


class MessageCreate(BaseModel):
    content: Question
    filters: FiltersIn = Field(default_factory=FiltersIn)
    options: RetrievalOptions = Field(default_factory=RetrievalOptions)


class CitationOut(BaseModel):
    ordinal: int
    chunk_id: uuid.UUID | None
    document_id: uuid.UUID | None
    document_title: str
    document_version: int
    page_start: int | None
    page_end: int | None
    section_path: list[str]
    quote: str


class MessageOut(BaseModel):
    id: uuid.UUID
    role: Literal["user", "assistant"]
    content: str
    answer_status: str | None
    details: dict[str, Any]
    citations: list[CitationOut]
    feedback: int | None
    created_at: datetime


class FeedbackIn(BaseModel):
    value: Literal[-1, 1]
    comment: Annotated[str, StringConstraints(max_length=2000)] | None = None


class SummarizeIn(BaseModel):
    style: Literal["brief", "detailed", "bullets"] = "brief"


class CompareIn(BaseModel):
    document_ids: list[uuid.UUID] = Field(min_length=2, max_length=2)
    aspects: (
        list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]]
        | None
    ) = Field(default=None, max_length=10)


class QuestionsIn(BaseModel):
    count: int = Field(default=5, ge=1, le=20)


class ExtractIn(BaseModel):
    schema_: dict[str, Any] = Field(alias="schema")
    instructions: Annotated[str, StringConstraints(max_length=2000)] | None = None
