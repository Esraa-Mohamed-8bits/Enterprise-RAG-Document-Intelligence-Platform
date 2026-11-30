from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol, runtime_checkable


@runtime_checkable
class Reranker(Protocol):
    """Cross-encoder: scores (query, passage) pairs jointly. Higher = more relevant.

    Scores are model-specific (often unnormalised logits), so thresholds must be
    calibrated per model.
    """

    @property
    def model_id(self) -> str: ...

    def score(self, query: str, passages: Sequence[str]) -> list[float]: ...
