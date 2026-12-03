"""Evaluation metrics against hand-computed values."""

from __future__ import annotations

import math

import pytest

from evaluation.metrics import (
    ChunkRef,
    Span,
    best_threshold,
    chunk_grade,
    grade,
    hit_at_k,
    locate,
    ndcg_at_k,
    precision_at_k,
    recall_at_k,
    reciprocal_rank,
    roc_auc,
)
from evaluation.stats import bootstrap_ci, paired_comparison

TEXT = "Intro line.\n\nThe nightly hotel limit is 150 EUR in most cities.\nIn London the limit is 220 EUR per night."


def test_locate_exact_ignores_whitespace_and_case() -> None:
    found = locate("d", "the NIGHTLY hotel   limit is 150 EUR", TEXT)
    assert found is not None and not found.fuzzy
    assert TEXT[found.span.start : found.span.end] == "The nightly hotel limit is 150 EUR"


def test_locate_fuzzy_for_ocr_noise() -> None:
    ocr = "Total arnount due: 18,940.00 EUR\nPayment due date: 15 August 2024"
    found = locate("inv", "Total amount due: 18,940.00 EUR", ocr)
    assert found is not None and found.fuzzy
    assert ocr[found.span.start : found.span.end] == "Total arnount due: 18,940.00 EUR"
    assert locate("inv", "Completely unrelated sentence here", ocr) is None


def test_grading() -> None:
    span = Span("d", 100, 200)
    assert grade(ChunkRef("c", "d", 50, 250), span) == 2  # contains span
    assert grade(ChunkRef("c", "d", 140, 400), span) == 1  # covers 60 % of span
    assert grade(ChunkRef("c", "d", 180, 400), span) == 0  # covers 20 % of span, 9 % of chunk
    assert grade(ChunkRef("c", "d", 150, 160), span) == 1  # inside a long span: 100 % of chunk
    assert grade(ChunkRef("c", "other", 100, 200), span) == 0  # different document
    assert chunk_grade(ChunkRef("c", "d", 0, 120), [span, Span("d", 0, 10)]) == 2


def test_ranked_metrics_hand_computed() -> None:
    gold = [Span("a", 0, 10), Span("b", 0, 10)]
    ranked = [
        ChunkRef("x", "z", 0, 10),  # irrelevant
        ChunkRef("y", "a", 0, 20),  # grade 2 for span a
        ChunkRef("w", "z", 0, 10),
        ChunkRef("v", "b", 5, 30),  # covers 50 % of span b -> grade 1
    ]
    assert recall_at_k(ranked, gold, 1) == 0
    assert recall_at_k(ranked, gold, 2) == 0.5
    assert recall_at_k(ranked, gold, 4) == 1.0
    assert precision_at_k(ranked, gold, 4) == 0.5
    assert hit_at_k(ranked, gold, 1) == 0 and hit_at_k(ranked, gold, 2) == 1
    assert reciprocal_rank(ranked, gold, 10) == 0.5
    assert reciprocal_rank(ranked, gold, 1) == 0.0
    all_chunks = [*ranked, ChunkRef("u", "b", 0, 10)]  # a perfect chunk for b exists
    dcg = (2**2 - 1) / math.log2(3) + (2**1 - 1) / math.log2(5)
    idcg = (2**2 - 1) / math.log2(2) + (2**2 - 1) / math.log2(3) + (2**1 - 1) / math.log2(4)
    assert ndcg_at_k(ranked, gold, all_chunks, 4) == pytest.approx(dcg / idcg)
    with pytest.raises(ValueError):
        recall_at_k(ranked, [], 3)


def test_auc_and_threshold() -> None:
    assert roc_auc([0.9, 0.8], [0.1, 0.2]) == 1.0
    assert roc_auc([0.5], [0.5]) == 0.5
    assert roc_auc([0.9, 0.3], [0.5, 0.1]) == 0.75
    threshold, balanced = best_threshold([0.9, 0.8, 0.4], [0.1, 0.5])
    assert threshold == 0.8
    assert balanced == pytest.approx((2 / 3 + 1) / 2)


def test_bootstrap_and_paired_comparison() -> None:
    estimate = bootstrap_ci([1.0] * 30 + [0.0] * 10)
    assert estimate.mean == 0.75 and estimate.low < 0.75 < estimate.high and estimate.n == 40
    assert bootstrap_ci([0.5] * 10).low == bootstrap_ci([0.5] * 10).high == 0.5

    same = paired_comparison([0.2, 0.5, 0.9] * 10, [0.2, 0.5, 0.9] * 10)
    assert same.mean_diff == 0 and same.p_value == 1.0
    better = paired_comparison([0.0] * 30, [1.0] * 30)
    assert better.mean_diff == 1.0 and better.p_value < 0.001
    noisy = paired_comparison([0, 1] * 15, [1, 0] * 15)
    assert noisy.mean_diff == 0 and noisy.p_value > 0.5
    with pytest.raises(ValueError):
        paired_comparison([1.0], [1.0, 2.0])
