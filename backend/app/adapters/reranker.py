"""Cross-encoder rerankers."""

from __future__ import annotations

import re
from collections.abc import Sequence

_WORD = re.compile(r"\w+")


class FastEmbedReranker:
    """ONNX cross-encoder via fastembed (e.g. ms-marco-MiniLM-L-6-v2, bge-reranker-base)."""

    def __init__(
        self, model_id: str, *, cache_dir: str | None = None, batch_size: int = 32
    ) -> None:
        from fastembed.rerank.cross_encoder import TextCrossEncoder

        self._model_id = model_id
        self._batch_size = batch_size
        self._model = TextCrossEncoder(model_id, cache_dir=cache_dir)

    @property
    def model_id(self) -> str:
        return self._model_id

    def score(self, query: str, passages: Sequence[str]) -> list[float]:
        if not passages:
            return []
        return [
            float(s) for s in self._model.rerank(query, list(passages), batch_size=self._batch_size)
        ]


class OverlapReranker:
    """Deterministic test double: fraction of query words present in the passage."""

    model_id = "fake/overlap-reranker"

    def score(self, query: str, passages: Sequence[str]) -> list[float]:
        wanted = {w.lower() for w in _WORD.findall(query) if len(w) > 2}
        if not wanted:
            return [0.0 for _ in passages]
        return [len(wanted & {w.lower() for w in _WORD.findall(p)}) / len(wanted) for p in passages]
