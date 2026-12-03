"""Retrieval experiments: real pipeline, real models, real Qdrant; no LLM involved."""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from functools import cache
from statistics import median
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain.retrieval import AccessScope, MetadataFilter
from app.retrieval.pipeline import RetrievalConfig, RetrievalPipeline
from evaluation.dataset import Dataset, Question
from evaluation.indexing import IndexedCorpus, IngestVariant, models_for, vector_index
from evaluation.metrics import (
    ChunkRef,
    LocatedSpan,
    Span,
    best_threshold,
    hit_at_k,
    locate,
    ndcg_at_k,
    precision_at_k,
    recall_at_k,
    reciprocal_rank,
    roc_auc,
)
from evaluation.stats import bootstrap_ci, paired_comparison

KS = (1, 3, 5, 10)
HEADLINE = ("recall@5", "mrr@10", "ndcg@10")


@dataclass(frozen=True)
class RetrievalSpec:
    name: str
    ingest: IngestVariant = field(default_factory=IngestVariant)
    strategy: str = "hybrid"
    fusion: str = "rrf"
    dense_weight: float = 0.5
    rerank: bool = True
    reranker_model: str = "Xenova/ms-marco-MiniLM-L-6-v2"
    candidates: int = 50
    rerank_candidates: int = 20
    top_k: int = 10
    max_chunks_per_document: int = 4

    def config(self) -> RetrievalConfig:
        return RetrievalConfig(
            strategy=self.strategy,  # type: ignore[arg-type]
            fusion=self.fusion,  # type: ignore[arg-type]
            dense_weight=self.dense_weight,
            candidates=self.candidates,
            condense_followups=False,
            multi_query=0,
            rerank=self.rerank,
            rerank_candidates=self.rerank_candidates,
            top_k=self.top_k,
            max_chunks_per_document=self.max_chunks_per_document,
            compress=False,
            retry_with_rewrite=False,
        )


@cache
def _reranker(model: str, cache_dir: str | None) -> Any:
    from app.adapters.reranker import FastEmbedReranker

    return FastEmbedReranker(model, cache_dir=cache_dir)


def locate_gold(
    corpus: IndexedCorpus, questions: list[Question]
) -> tuple[dict[str, list[LocatedSpan]], dict[str, int]]:
    texts = {name: corpus.document_text(name) for name in corpus.chunks}
    located: dict[str, list[LocatedSpan]] = {}
    counts = {"exact": 0, "fuzzy": 0, "unlocatable": 0}
    for q in questions:
        spans = []
        for g in q.gold:
            found = locate(g.doc, g.quote, texts.get(g.doc, ""))
            if found is None:
                counts["unlocatable"] += 1
                continue
            counts["fuzzy" if found.fuzzy else "exact"] += 1
            spans.append(found)
        located[q.id] = spans
    return located, counts


async def run_spec(
    spec: RetrievalSpec,
    corpus: IndexedCorpus,
    questions: list[Question],
    factory: async_sessionmaker[AsyncSession],
) -> dict[str, Any]:
    settings = corpus.settings
    dense, sparse, counter = models_for(spec.ingest.embedding_model, settings.model_cache_dir)
    index = vector_index(settings, dense.dimension)
    pipeline = RetrievalPipeline(
        embedder=dense,
        sparse=sparse,
        index=index,
        reranker=_reranker(spec.reranker_model, settings.model_cache_dir) if spec.rerank else None,
        llm=None,
        counter=counter,
    )
    config = spec.config()
    scope = AccessScope(
        org_id=corpus.principal.org_id,
        user_id=corpus.principal.user_id,
        workspace_ids=frozenset({corpus.workspace_id}),
    )
    gold, gold_counts = locate_gold(corpus, questions)
    all_chunks = {
        name: [ChunkRef(c.chunk_id, c.doc, c.start, c.end) for c in chunks]
        for name, chunks in corpus.chunks.items()
    }

    per_question: list[dict[str, Any]] = []
    async with factory() as db:
        for q in questions:
            started = time.perf_counter()
            result = await pipeline.retrieve(
                db,
                corpus.principal,
                q.question,
                scope=scope,
                filters=MetadataFilter(),
                config=config,
            )
            wall_ms = (time.perf_counter() - started) * 1000
            ranked = [
                ChunkRef(
                    str(c.chunk.chunk_id),
                    corpus.doc_names[c.chunk.document_id],
                    c.chunk.char_start or 0,
                    c.chunk.char_end or 0,
                )
                for c in result.chunks
            ]
            row: dict[str, Any] = {
                "id": q.id,
                "category": q.category,
                "answerable": q.answerable,
                "top_score": result.chunks[0].score if result.chunks else None,
                "latency_ms": round(wall_ms, 1),
                "stage_ms": result.timings_ms,
                "ranked_docs": [r.doc for r in ranked[:5]],
            }
            spans: list[Span] = [s.span for s in gold[q.id]]
            if q.answerable and spans:
                pool = [c for name in {s.doc for s in spans} for c in all_chunks.get(name, [])]
                for k in KS:
                    row[f"recall@{k}"] = recall_at_k(ranked, spans, k)
                    row[f"hit@{k}"] = hit_at_k(ranked, spans, k)
                row["precision@5"] = precision_at_k(ranked, spans, 5)
                row["mrr@10"] = reciprocal_rank(ranked, spans, 10)
                row["ndcg@10"] = ndcg_at_k(ranked, spans, pool, 10)
            per_question.append(row)
    await index._client.close()
    return {
        "spec": {**asdict(spec), "ingest": asdict(spec.ingest)},
        "retrieval_config": asdict(config),
        "corpus": {"key": corpus.key, **corpus.ingestion_metrics},
        "gold_location": gold_counts,
        "per_question": per_question,
        "summary": summarise(per_question),
    }


def summarise(rows: list[dict[str, Any]]) -> dict[str, Any]:
    scored = [r for r in rows if "recall@5" in r]
    metrics = (
        [f"recall@{k}" for k in KS]
        + [f"hit@{k}" for k in KS]
        + ["precision@5", "mrr@10", "ndcg@10"]
    )
    summary: dict[str, Any] = {"n_scored": len(scored), "metrics": {}}
    for m in metrics:
        if scored:
            est = bootstrap_ci([r[m] for r in scored])
            summary["metrics"][m] = {"mean": est.mean, "low": est.low, "high": est.high}
    categories: dict[str, list[dict[str, Any]]] = {}
    for r in scored:
        categories.setdefault(r["category"], []).append(r)
    summary["by_category"] = {
        cat: {"n": len(rs), **{m: sum(r[m] for r in rs) / len(rs) for m in HEADLINE}}
        for cat, rs in sorted(categories.items())
    }
    latencies = sorted(r["latency_ms"] for r in rows)
    summary["latency_ms"] = {
        "p50": median(latencies),
        "p95": latencies[min(len(latencies) - 1, int(0.95 * len(latencies)))],
    }
    rerank = [r["stage_ms"].get("rerank") for r in rows if r["stage_ms"].get("rerank") is not None]
    if rerank:
        summary["latency_ms"]["rerank_p50"] = median(rerank)
    positives = [r["top_score"] for r in rows if r["answerable"] and r["top_score"] is not None]
    negatives = [r["top_score"] for r in rows if not r["answerable"] and r["top_score"] is not None]
    if positives and negatives:
        threshold, balanced = best_threshold(positives, negatives)
        summary["abstention"] = {
            "auc": roc_auc(positives, negatives),
            "best_threshold": threshold,
            "balanced_accuracy": balanced,
            "n_answerable": len(positives),
            "n_unanswerable": len(negatives),
        }
    return summary


def compare_runs(baseline: dict[str, Any], other: dict[str, Any]) -> dict[str, Any]:
    base_rows = {r["id"]: r for r in baseline["per_question"] if "recall@5" in r}
    other_rows = {r["id"]: r for r in other["per_question"] if "recall@5" in r}
    shared = sorted(base_rows.keys() & other_rows.keys())
    result: dict[str, Any] = {"n": len(shared)}
    for m in HEADLINE:
        cmp = paired_comparison(
            [base_rows[i][m] for i in shared], [other_rows[i][m] for i in shared]
        )
        result[m] = {
            "diff": cmp.mean_diff,
            "low": cmp.low,
            "high": cmp.high,
            "p_value": cmp.p_value,
        }
    return result


def questions_for(dataset: Dataset, split: str) -> list[Question]:
    return dataset.select(split)
