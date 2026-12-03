"""Configurable retrieval pipeline (see docs/06-retrieval-and-generation.md).

condense follow-up → (multi-query) → dense / BM25 per query → fusion → hydrate through
the authorisation predicate → dedupe → rerank → per-document cap → sufficiency gate →
(compression) → context budget. If nothing relevant is found, the query is rewritten
once and retrieval retried.

Every stage is optional and driven by :class:`RetrievalConfig`, whose full value is
stored with each retrieval trace so results are reproducible and comparable.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import asdict, dataclass, field, replace
from typing import Any, Literal

from anyio import to_thread
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.logging import get_logger
from app.domain.retrieval import AccessScope, MetadataFilter, ScoredChunk
from app.llm import prompts
from app.ports.embeddings import EmbeddingModel, SparseEncoder, TokenCounter
from app.ports.llm import LLMError, LLMMessage, LLMProvider, LLMRequest, LLMResult
from app.ports.reranker import Reranker
from app.ports.vector_index import VectorIndex
from app.retrieval.fusion import reciprocal_rank_fusion, weighted_fusion
from app.retrieval.hydrate import HydratedChunk, hydrate
from app.services.authz import Principal

logger = get_logger(__name__)
_SENTENCES = re.compile(r"(?<=[.!?])\s+|\n+")
MAX_QUERY_CHARS = 1000


@dataclass(frozen=True)
class RetrievalConfig:
    strategy: Literal["dense", "bm25", "hybrid"] = "hybrid"
    fusion: Literal["rrf", "weighted"] = "rrf"
    rrf_k: int = 60
    dense_weight: float = 0.5
    candidates: int = 50
    condense_followups: bool = True
    multi_query: int = 0
    rerank: bool = True
    rerank_candidates: int = 20
    top_k: int = 8
    max_chunks_per_document: int = 4
    min_rerank_score: float | None = None
    compress: bool = False
    context_token_budget: int = 6000
    retry_with_rewrite: bool = True

    @classmethod
    def from_settings(cls, settings: Settings, **overrides: Any) -> RetrievalConfig:
        base = cls(
            candidates=settings.retrieval_candidates,
            rerank_candidates=settings.rerank_candidates,
            top_k=settings.rerank_top_k,
            max_chunks_per_document=settings.max_chunks_per_document,
            min_rerank_score=settings.min_rerank_score,
            context_token_budget=settings.context_token_budget,
        )
        return replace(base, **overrides)


@dataclass
class RetrievedChunk:
    chunk: HydratedChunk
    score: float
    scores: dict[str, float | int | None]
    excerpt: str


@dataclass
class RetrievalResult:
    query: str
    search_queries: list[str]
    chunks: list[RetrievedChunk]
    sufficient: bool
    reason: str | None
    timings_ms: dict[str, int] = field(default_factory=dict)
    candidates: list[dict[str, Any]] = field(default_factory=list)
    llm_calls: list[tuple[str, LLMResult]] = field(default_factory=list)


class RetrievalPipeline:
    def __init__(
        self,
        *,
        embedder: EmbeddingModel,
        sparse: SparseEncoder,
        index: VectorIndex,
        reranker: Reranker | None,
        llm: LLMProvider | None,
        counter: TokenCounter,
    ) -> None:
        self.embedder = embedder
        self.sparse = sparse
        self.index = index
        self.reranker = reranker
        self.llm = llm
        self.counter = counter

    async def retrieve(
        self,
        db: AsyncSession,
        principal: Principal,
        query: str,
        *,
        scope: AccessScope | None,
        filters: MetadataFilter,
        config: RetrievalConfig,
        history: list[LLMMessage] | None = None,
    ) -> RetrievalResult:
        query = query.strip()[:MAX_QUERY_CHARS]
        result = RetrievalResult(
            query=query, search_queries=[], chunks=[], sufficient=False, reason=None
        )
        if scope is None:
            result.reason = "no_accessible_documents"
            return result
        clock = _Clock(result.timings_ms)

        standalone = query
        if history and config.condense_followups and self.llm is not None:
            standalone = await self._llm_text(
                result,
                "condense",
                prompts.CONDENSE_SYSTEM,
                [*history, LLMMessage("user", prompts.condense_user_message(query))],
                fallback=query,
            )
            clock.lap("condense")

        queries = [standalone]
        if config.multi_query > 0 and self.llm is not None:
            queries += await self._multi_query(result, standalone, config.multi_query)
            clock.lap("multi_query")

        await self._search(db, principal, result, queries, scope, filters, config, clock)

        if not result.sufficient and config.retry_with_rewrite and self.llm is not None:
            rewritten = await self._llm_text(
                result,
                "rewrite",
                prompts.REWRITE_SYSTEM,
                [LLMMessage("user", prompts.condense_user_message(standalone))],
                fallback="",
            )
            clock.lap("rewrite")
            if rewritten and rewritten.lower() != standalone.lower():
                await self._search(
                    db, principal, result, [rewritten], scope, filters, config, clock
                )
        result.timings_ms["total"] = sum(v for k, v in result.timings_ms.items() if k != "total")
        return result

    # -- query side -------------------------------------------------------------------

    async def _llm_text(
        self,
        result: RetrievalResult,
        purpose: str,
        system: str,
        messages: list[LLMMessage],
        *,
        fallback: str,
    ) -> str:
        assert self.llm is not None
        try:
            response = await self.llm.complete(
                LLMRequest(system=system, messages=messages, purpose=purpose, max_tokens=4000)
            )
        except LLMError as exc:  # query rewriting is an optimisation: degrade gracefully
            logger.warning("query_llm_failed", purpose=purpose, error=str(exc))
            return fallback
        result.llm_calls.append((purpose, response))
        text = " ".join(response.text.split())[:MAX_QUERY_CHARS]
        return text if text and not response.refused else fallback

    async def _multi_query(self, result: RetrievalResult, question: str, count: int) -> list[str]:
        assert self.llm is not None
        try:
            response = await self.llm.complete(
                LLMRequest(
                    system=prompts.MULTI_QUERY_SYSTEM,
                    messages=[LLMMessage("user", prompts.condense_user_message(question))],
                    purpose="multi_query",
                    max_tokens=4000,
                    json_schema=prompts.MULTI_QUERY_SCHEMA,
                )
            )
            result.llm_calls.append(("multi_query", response))
            raw = json.loads(response.text).get("queries", [])
        except (LLMError, ValueError, AttributeError) as exc:
            logger.warning("multi_query_failed", error=type(exc).__name__)
            return []
        seen = {question.lower()}
        extra = []
        for q in raw:
            q = " ".join(str(q).split())[:MAX_QUERY_CHARS]
            if q and q.lower() not in seen:
                seen.add(q.lower())
                extra.append(q)
        return extra[:count]

    # -- retrieval ------------------------------------------------------------------------

    async def _search(
        self,
        db: AsyncSession,
        principal: Principal,
        result: RetrievalResult,
        queries: list[str],
        scope: AccessScope,
        filters: MetadataFilter,
        config: RetrievalConfig,
        clock: _Clock,
    ) -> None:
        result.search_queries = queries
        dense_lists: list[list[ScoredChunk]] = []
        sparse_lists: list[list[ScoredChunk]] = []
        for q in queries:
            if config.strategy in ("dense", "hybrid"):
                vector = await to_thread.run_sync(self.embedder.embed_query, q)
                dense_lists.append(
                    await self.index.search_dense(vector, scope, filters, config.candidates)
                )
            if config.strategy in ("bm25", "hybrid"):
                sparse_vector = await to_thread.run_sync(self.sparse.encode_query, q)
                sparse_lists.append(
                    await self.index.search_sparse(sparse_vector, scope, filters, config.candidates)
                )
        clock.lap("search")

        if config.fusion == "weighted" and config.strategy == "hybrid" and len(queries) == 1:
            fused = weighted_fusion(
                dense_lists[0], sparse_lists[0], dense_weight=config.dense_weight
            )
        else:
            fused = reciprocal_rank_fusion([*dense_lists, *sparse_lists], k=config.rrf_k)
        fused = fused[: config.candidates]
        ranks = _best_ranks(dense_lists)
        sparse_ranks = _best_ranks(sparse_lists)

        hydrated = await hydrate(db, principal, [cid for cid, _ in fused])
        clock.lap("hydrate")

        seen_hashes: set[bytes] = set()
        ordered: list[RetrievedChunk] = []
        for cid, fused_score in fused:
            chunk = hydrated.get(cid)
            if chunk is None or chunk.content_hash in seen_hashes:
                continue
            seen_hashes.add(chunk.content_hash)
            ordered.append(
                RetrievedChunk(
                    chunk=chunk,
                    score=fused_score,
                    scores={
                        "dense_rank": ranks.get(cid),
                        "bm25_rank": sparse_ranks.get(cid),
                        "fused": round(fused_score, 6),
                        "rerank": None,
                    },
                    excerpt=chunk.text,
                )
            )

        if config.rerank and self.reranker is not None and ordered:
            head = ordered[: config.rerank_candidates]
            scores = await to_thread.run_sync(
                self.reranker.score, queries[0], [rerank_text(c.chunk) for c in head]
            )
            for item, score in zip(head, scores, strict=True):
                item.score = score
                item.scores["rerank"] = round(score, 6)
            ordered = sorted(head, key=lambda c: -c.score)
            clock.lap("rerank")

        selected: list[RetrievedChunk] = []
        per_document: dict[Any, int] = {}
        for item in ordered:
            count = per_document.get(item.chunk.document_id, 0)
            if count >= config.max_chunks_per_document:
                continue
            per_document[item.chunk.document_id] = count + 1
            selected.append(item)
            if len(selected) >= config.top_k:
                break

        result.candidates = [
            {"chunk_id": str(c.chunk.chunk_id), "document_id": str(c.chunk.document_id), **c.scores}
            for c in ordered[:50]
        ]
        if not selected:
            result.chunks, result.sufficient, result.reason = [], False, "no_results"
            return
        if (
            config.rerank
            and config.min_rerank_score is not None
            and selected[0].score < config.min_rerank_score
        ):
            result.chunks, result.sufficient, result.reason = selected, False, "low_relevance"
            return

        if config.compress and self.reranker is not None:
            await self._compress(queries[0], selected, config)
            clock.lap("compress")
        result.chunks = self._fit_budget(selected, config.context_token_budget)
        result.sufficient, result.reason = True, None

    async def _compress(
        self, query: str, chunks: list[RetrievedChunk], config: RetrievalConfig
    ) -> None:
        """Keep the sentences most relevant to the query, in original order."""
        assert self.reranker is not None
        per_chunk = max(64, config.context_token_budget // max(1, len(chunks)))
        for item in chunks:
            sentences = [s.strip() for s in _SENTENCES.split(item.chunk.text) if s.strip()]
            if len(sentences) <= 2:
                continue
            scores = await to_thread.run_sync(self.reranker.score, query, sentences)
            keep: set[int] = set()
            used = 0
            for i in sorted(range(len(sentences)), key=lambda i: -scores[i]):
                tokens = self.counter.count(sentences[i])
                if keep and used + tokens > per_chunk:
                    continue
                keep.add(i)
                used += tokens
            item.excerpt = " ".join(sentences[i] for i in sorted(keep))

    def _fit_budget(self, chunks: list[RetrievedChunk], budget: int) -> list[RetrievedChunk]:
        kept: list[RetrievedChunk] = []
        used = 0
        for item in chunks:
            tokens = self.counter.count(item.excerpt)
            if kept and used + tokens > budget:
                break
            kept.append(item)
            used += tokens
        return kept


def rerank_text(chunk: HydratedChunk) -> str:
    """What the cross-encoder scores: the chunk *with* its document title and section path.

    The embedder sees the heading path (``embedding_text`` at ingestion), so the
    reranker must too. Without it, structurally identical sections of different
    documents (e.g. the "Fees" section of ten contracts) are indistinguishable to the
    reranker. The evaluation found exactly that (docs/evaluation-report.md).
    """
    context = " > ".join(chunk.section_path)
    header = f"{chunk.document_title}: {context}" if context else chunk.document_title
    return f"{header}\n{chunk.text}"


def _best_ranks(lists: list[list[ScoredChunk]]) -> dict[Any, int]:
    """Best (lowest) rank of each chunk across the per-query result lists."""
    best: dict[Any, int] = {}
    for results in lists:
        for hit in results:
            best[hit.chunk.chunk_id] = min(best.get(hit.chunk.chunk_id, hit.rank), hit.rank)
    return best


class _Clock:
    def __init__(self, timings: dict[str, int]) -> None:
        self.timings = timings
        self.last = time.perf_counter()

    def lap(self, name: str) -> None:
        now = time.perf_counter()
        self.timings[name] = self.timings.get(name, 0) + round((now - self.last) * 1000)
        self.last = now


def config_snapshot(config: RetrievalConfig) -> dict[str, Any]:
    return asdict(config)
