"""Rank fusion for hybrid retrieval."""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from app.domain.retrieval import ScoredChunk


def reciprocal_rank_fusion(
    result_lists: Sequence[Sequence[ScoredChunk]], *, k: int = 60
) -> list[tuple[uuid.UUID, float]]:
    """``score(d) = sum over lists of 1 / (k + rank(d))``. Ranks are 1-based.

    Rank-based, so no calibration is needed between dense cosine and BM25 scores.
    Ties are broken by chunk id for determinism.
    """
    scores: dict[uuid.UUID, float] = {}
    for results in result_lists:
        for rank, hit in enumerate(results, start=1):
            scores[hit.chunk.chunk_id] = scores.get(hit.chunk.chunk_id, 0.0) + 1.0 / (k + rank)
    return sorted(scores.items(), key=lambda item: (-item[1], str(item[0])))


def weighted_fusion(
    dense: Sequence[ScoredChunk], sparse: Sequence[ScoredChunk], *, dense_weight: float
) -> list[tuple[uuid.UUID, float]]:
    """Convex combination of min-max normalised scores (a missing score counts as 0)."""

    def normalise(results: Sequence[ScoredChunk]) -> dict[uuid.UUID, float]:
        if not results:
            return {}
        values = [r.score for r in results]
        low, high = min(values), max(values)
        span = high - low
        return {r.chunk.chunk_id: (r.score - low) / span if span else 1.0 for r in results}

    d, s = normalise(dense), normalise(sparse)
    combined = {
        cid: dense_weight * d.get(cid, 0.0) + (1 - dense_weight) * s.get(cid, 0.0)
        for cid in d.keys() | s.keys()
    }
    return sorted(combined.items(), key=lambda item: (-item[1], str(item[0])))
