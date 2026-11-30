from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol, runtime_checkable


@runtime_checkable
class EmbeddingModel(Protocol):
    """Dense text embedder (e.g. a Hugging Face sentence-transformers model).

    Many retrieval models use different prefixes/instructions for queries and
    passages (E5: ``query:``/``passage:``; BGE: a query instruction), hence the
    two separate methods.
    """

    @property
    def model_id(self) -> str: ...

    @property
    def dimension(self) -> int: ...

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...
