from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from app.domain.retrieval import SparseVector


@runtime_checkable
class EmbeddingModel(Protocol):
    """Dense text embedder (e.g. BGE via ONNX Runtime).

    Many retrieval models use different prefixes/instructions for queries and
    passages (E5: ``query:``/``passage:``; BGE: a query instruction), hence the
    two separate methods. Vectors are L2-normalised.
    """

    @property
    def model_id(self) -> str: ...

    @property
    def dimension(self) -> int: ...

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


@runtime_checkable
class SparseEncoder(Protocol):
    """Keyword (BM25-style) encoder producing term-frequency sparse vectors.

    IDF is applied by the vector index at query time, so document vectors never
    need re-encoding as the corpus changes.
    """

    @property
    def model_id(self) -> str: ...

    def encode_documents(self, texts: Sequence[str]) -> list[SparseVector]: ...

    def encode_query(self, text: str) -> SparseVector: ...


@runtime_checkable
class TokenCounter(Protocol):
    """Counts tokens with the embedding model's own tokenizer (used for chunk sizing)."""

    def count(self, text: str) -> int: ...
