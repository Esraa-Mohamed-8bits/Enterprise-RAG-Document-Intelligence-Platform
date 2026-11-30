from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from app.domain.retrieval import ScoredChunk


@runtime_checkable
class Reranker(Protocol):
    """Cross-encoder reranker: scores (query, passage) pairs jointly."""

    @property
    def model_id(self) -> str: ...

    def rerank(
        self, query: str, candidates: Sequence[ScoredChunk], top_k: int
    ) -> list[ScoredChunk]: ...
