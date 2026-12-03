"""Retrieval metrics over gold *evidence spans* (chunking-independent).

A gold label is a quote from a document. It is located in the document's indexed text
as a character span, and a retrieved chunk's relevance to that span is graded by
character overlap:

    2  the chunk contains the whole span
    1  the chunk covers >= 50 % of the span, or the span covers >= 50 % of the chunk
    0  otherwise

Definitions for one question with gold spans G and a ranked list L truncated at K:

    Recall@K     fraction of spans in G with at least one relevant (grade >= 1) chunk in L@K
    Precision@K  (number of chunks in L@K with grade >= 1) / K
    Hit@K        1 if any chunk in L@K is relevant, else 0
    MRR@K        1 / rank of the first relevant chunk in L@K (0 if none)
    nDCG@K       DCG@K / IDCG@K with DCG = sum (2^grade - 1) / log2(rank + 1); the ideal
                 ranking is built from the grades of every chunk of the gold documents
"""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher

FUZZY_THRESHOLD = 0.8
_TOKEN = re.compile(r"\S+")
_STRIP = re.compile(r"^\W+|\W+$")


@dataclass(frozen=True, slots=True)
class Span:
    doc: str
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class LocatedSpan:
    span: Span
    fuzzy: bool


@dataclass(frozen=True, slots=True)
class ChunkRef:
    chunk_id: str
    doc: str
    start: int
    end: int


def _norm_token(token: str) -> str:
    return _STRIP.sub("", token.lower())


def locate(doc: str, quote: str, text: str) -> LocatedSpan | None:
    """Find ``quote`` in ``text``: exactly (whitespace/case-insensitive) or, failing that,
    by fuzzy word matching (for OCR noise). Returns None if it cannot be found."""
    words = quote.split()
    if not words:
        return None
    pattern = r"\s+".join(re.escape(w) for w in words)
    match = re.search(pattern, text, re.IGNORECASE)
    if match:
        return LocatedSpan(Span(doc, match.start(), match.end()), fuzzy=False)

    tokens = [(m.start(), m.end(), _norm_token(m.group())) for m in _TOKEN.finditer(text)]
    target = [_norm_token(w) for w in words]
    best: tuple[float, int, int] = (0.0, 0, 0)
    for size in {len(target) - 1, len(target), len(target) + 1}:
        if size <= 0:
            continue
        for i in range(0, max(0, len(tokens) - size) + 1):
            window = [t[2] for t in tokens[i : i + size]]
            ratio = SequenceMatcher(None, window, target).ratio()
            if ratio > best[0]:
                best = (ratio, i, i + size)
    ratio, i, j = best
    if ratio < FUZZY_THRESHOLD or j == 0:
        return None
    return LocatedSpan(Span(doc, tokens[i][0], tokens[j - 1][1]), fuzzy=True)


def grade(chunk: ChunkRef, span: Span) -> int:
    if chunk.doc != span.doc:
        return 0
    overlap = max(0, min(chunk.end, span.end) - max(chunk.start, span.start))
    if overlap == 0:
        return 0
    if chunk.start <= span.start and chunk.end >= span.end:
        return 2
    span_len, chunk_len = span.end - span.start, chunk.end - chunk.start
    return 1 if overlap / span_len >= 0.5 or (chunk_len and overlap / chunk_len >= 0.5) else 0


def chunk_grade(chunk: ChunkRef, spans: Sequence[Span]) -> int:
    return max((grade(chunk, s) for s in spans), default=0)


def recall_at_k(ranked: Sequence[ChunkRef], spans: Sequence[Span], k: int) -> float:
    if not spans:
        raise ValueError("recall is undefined without gold spans")
    top = ranked[:k]
    covered = sum(1 for s in spans if any(grade(c, s) >= 1 for c in top))
    return covered / len(spans)


def precision_at_k(ranked: Sequence[ChunkRef], spans: Sequence[Span], k: int) -> float:
    return sum(1 for c in ranked[:k] if chunk_grade(c, spans) >= 1) / k


def hit_at_k(ranked: Sequence[ChunkRef], spans: Sequence[Span], k: int) -> float:
    return 1.0 if any(chunk_grade(c, spans) >= 1 for c in ranked[:k]) else 0.0


def reciprocal_rank(ranked: Sequence[ChunkRef], spans: Sequence[Span], k: int) -> float:
    for rank, chunk in enumerate(ranked[:k], start=1):
        if chunk_grade(chunk, spans) >= 1:
            return 1.0 / rank
    return 0.0


def _dcg(grades: Sequence[int]) -> float:
    return float(sum((2**g - 1) / math.log2(rank + 1) for rank, g in enumerate(grades, start=1)))


def ndcg_at_k(
    ranked: Sequence[ChunkRef], spans: Sequence[Span], all_chunks: Sequence[ChunkRef], k: int
) -> float:
    ideal = sorted((chunk_grade(c, spans) for c in all_chunks), reverse=True)[:k]
    idcg = _dcg(ideal)
    if idcg == 0:
        return 0.0
    return _dcg([chunk_grade(c, spans) for c in ranked[:k]]) / idcg


def roc_auc(positives: Sequence[float], negatives: Sequence[float]) -> float:
    """Probability that a random positive scores above a random negative (ties = 0.5)."""
    if not positives or not negatives:
        raise ValueError("AUC needs both classes")
    wins = sum(1.0 if p > n else 0.5 if p == n else 0.0 for p in positives for n in negatives)
    return wins / (len(positives) * len(negatives))


def best_threshold(positives: Sequence[float], negatives: Sequence[float]) -> tuple[float, float]:
    """Threshold maximising balanced accuracy (score >= t means "answerable")."""
    best = (float("-inf"), 0.0)
    for t in sorted(set(positives) | set(negatives)):
        tpr = sum(p >= t for p in positives) / len(positives)
        tnr = sum(n < t for n in negatives) / len(negatives)
        if (tpr + tnr) / 2 > best[1]:
            best = (t, (tpr + tnr) / 2)
    return best
