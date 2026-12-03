"""Ingestion pipeline: job claim → extract → clean → chunk → embed → store → index → activate.

Crash safety: every step is idempotent. Chunk ids (= Qdrant point ids) are
deterministic per (document, version, index); chunk rows for a version are
replaced, not appended; and a version only becomes visible when the final
activation transaction sets ``documents.current_version``. A worker that dies at
any point leaves the job ``running``; once its lease expires the job is claimed
again and re-run from the start.
"""

from __future__ import annotations

import hashlib
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any

from anyio import to_thread
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.logging import get_logger
from app.db.models import ChunkRecord, Document, DocumentStatus, IngestionJob, JobStatus
from app.domain.retrieval import Chunk
from app.ingestion import injection
from app.ingestion.chunking import TextChunk, embedding_text, make_chunker
from app.ingestion.clean import clean_blocks
from app.ingestion.extractors import extract
from app.ingestion.types import (
    MIME_TO_TYPE,
    NO_TEXT,
    UNSUPPORTED_TYPE,
    ExtractedDocument,
    IngestionError,
    PdfOptions,
)
from app.ports.embeddings import EmbeddingModel, SparseEncoder, TokenCounter
from app.ports.storage import ObjectStorage
from app.ports.vector_index import VectorIndex

logger = get_logger(__name__)

CHUNK_NAMESPACE = uuid.UUID("6f4b1f5e-2f3c-4c43-9a8e-6f8d2b1a9c10")
PIPELINE_VERSION = "1"
INTERNAL_ERROR = "internal_error"


class JobOutcome(StrEnum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    RETRY = "retry"
    SKIPPED = "skipped"


@dataclass
class IngestionDeps:
    settings: Settings
    session_factory: async_sessionmaker[AsyncSession]
    storage: ObjectStorage
    embedder: EmbeddingModel
    sparse: SparseEncoder
    counter: TokenCounter
    index: VectorIndex


@dataclass
class _Claim:
    job_id: uuid.UUID
    document_id: uuid.UUID
    org_id: uuid.UUID
    workspace_id: uuid.UUID
    version: int
    attempt: int
    storage_key: str
    mime_type: str
    restricted: bool
    collection_id: uuid.UUID | None
    tags: tuple[str, ...]


@dataclass
class _Prepared:
    records: list[ChunkRecord]
    chunks: list[Chunk]
    dense: list[list[float]]
    sparse: list[Any]
    extracted: ExtractedDocument
    metrics: dict[str, Any] = field(default_factory=dict)


def chunk_id(document_id: uuid.UUID, version: int, index: int) -> uuid.UUID:
    return uuid.uuid5(CHUNK_NAMESPACE, f"{document_id}:{version}:{index}")


def pipeline_config(settings: Settings) -> dict[str, Any]:
    """Snapshot stored on each job so any indexed version can be traced to its configuration."""
    return {
        "pipeline_version": PIPELINE_VERSION,
        "chunker": settings.chunking_strategy,
        "chunk_size_tokens": settings.chunk_size_tokens,
        "chunk_overlap_tokens": settings.chunk_overlap_tokens,
        "heading_prefix_max_tokens": settings.heading_prefix_max_tokens,
        "embedding_model": settings.embedding_model,
        "sparse_model": settings.sparse_model,
        "ocr": {
            "enabled": settings.ocr_enabled,
            "language": settings.ocr_language,
            "dpi": settings.ocr_dpi,
        },
    }


def _now() -> datetime:
    return datetime.now(UTC)


async def _claim(deps: IngestionDeps, job_id: uuid.UUID) -> _Claim | JobOutcome:
    settings = deps.settings
    async with deps.session_factory() as db:
        job = (
            await db.execute(
                select(IngestionJob)
                .where(IngestionJob.id == job_id)
                .with_for_update(skip_locked=True)
            )
        ).scalar_one_or_none()
        if job is None:  # unknown, or another worker holds the row lock right now
            return JobOutcome.SKIPPED
        if job.status in (JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED):
            return JobOutcome.SKIPPED
        lease_expired = job.started_at is None or job.started_at < _now() - timedelta(
            seconds=settings.job_lease_seconds
        )
        if job.status is JobStatus.RUNNING and not lease_expired:
            return JobOutcome.SKIPPED

        doc = await db.get(Document, job.document_id, with_for_update=True)
        if doc is None or doc.deleted_at is not None or doc.status is DocumentStatus.DELETING:
            job.status, job.finished_at = JobStatus.CANCELLED, _now()
            await db.commit()
            return JobOutcome.SKIPPED
        if job.document_version != doc.latest_version:
            job.status, job.finished_at, job.error_code = JobStatus.CANCELLED, _now(), "superseded"
            await db.commit()
            return JobOutcome.SKIPPED
        if job.attempt >= settings.max_ingest_attempts:
            await _fail(db, job, doc, INTERNAL_ERROR, "Processing failed after several attempts")
            return JobOutcome.FAILED

        job.attempt += 1
        job.status, job.started_at, job.stage, job.progress = (
            JobStatus.RUNNING,
            _now(),
            "extract",
            0.05,
        )
        job.error_code = job.error_detail = None
        if doc.current_version == 0:
            doc.status = DocumentStatus.PROCESSING
        claim = _Claim(
            job_id=job.id,
            document_id=doc.id,
            org_id=doc.org_id,
            workspace_id=doc.workspace_id,
            version=job.document_version,
            attempt=job.attempt,
            storage_key=doc.storage_key,
            mime_type=doc.mime_type,
            restricted=doc.acl_mode.value == "restricted",
            collection_id=doc.collection_id,
            tags=tuple(doc.tags),
        )
        await db.commit()
        return claim


async def _fail(
    db: AsyncSession, job: IngestionJob, doc: Document, code: str, message: str
) -> None:
    job.status, job.finished_at = JobStatus.FAILED, _now()
    job.error_code, job.error_detail = code, message[:2000]
    if doc.current_version == 0:  # a failed re-index keeps serving the previous version
        doc.status = DocumentStatus.FAILED
        doc.error_code, doc.error_message = code, message[:500]
    await db.commit()


async def _set_stage(deps: IngestionDeps, job_id: uuid.UUID, stage: str, progress: float) -> None:
    async with deps.session_factory() as db:
        job = await db.get(IngestionJob, job_id)
        if job is not None and job.status is JobStatus.RUNNING:
            job.stage, job.progress = stage, progress
            await db.commit()


def _prepare(deps: IngestionDeps, claim: _Claim, data: bytes) -> _Prepared:
    """CPU-bound work, run in a worker thread."""
    settings = deps.settings
    metrics: dict[str, Any] = {}
    doc_type = MIME_TO_TYPE.get(claim.mime_type)
    if doc_type is None:
        raise IngestionError(UNSUPPORTED_TYPE, f"Unsupported stored type {claim.mime_type}")

    t0 = time.perf_counter()
    extracted = extract(
        data,
        doc_type,
        PdfOptions(
            max_pages=settings.max_pdf_pages,
            ocr_enabled=settings.ocr_enabled,
            ocr_language=settings.ocr_language,
            ocr_dpi=settings.ocr_dpi,
            ocr_min_chars=settings.ocr_min_chars_per_page,
            ocr_page_timeout_s=settings.ocr_page_timeout_seconds,
        ),
    )
    metrics["extract_ms"] = round((time.perf_counter() - t0) * 1000)

    t0 = time.perf_counter()
    blocks, hidden = clean_blocks(extracted.blocks)
    if not blocks:
        raise IngestionError(NO_TEXT, "No text could be extracted from the document")
    chunker = make_chunker(
        settings.chunking_strategy,
        deps.counter,
        max_tokens=settings.chunk_size_tokens,
        overlap_tokens=settings.chunk_overlap_tokens,
    )
    result = chunker.chunk(blocks)
    metrics["chunk_ms"] = round((time.perf_counter() - t0) * 1000)

    t0 = time.perf_counter()
    texts = [
        embedding_text(
            c, counter=deps.counter, max_prefix_tokens=settings.heading_prefix_max_tokens
        )
        for c in result.chunks
    ]
    dense: list[list[float]] = []
    sparse: list[Any] = []
    batch = settings.embedding_batch_size
    for i in range(0, len(texts), batch):
        dense.extend(deps.embedder.embed_documents(texts[i : i + batch]))
        sparse.extend(deps.sparse.encode_documents(texts[i : i + batch]))
    metrics["embed_ms"] = round((time.perf_counter() - t0) * 1000)

    records, chunks = [], []
    for c in result.chunks:
        records.append(_record(claim, c, blocks, hidden, deps.embedder.model_id))
        chunks.append(
            Chunk(
                chunk_id=chunk_id(claim.document_id, claim.version, c.index),
                document_id=claim.document_id,
                document_version=claim.version,
                org_id=claim.org_id,
                workspace_id=claim.workspace_id,
                restricted=claim.restricted,
                chunk_index=c.index,
                text=c.text,
                page_start=c.page_start,
                page_end=c.page_end,
                section_path=c.section_path,
                char_start=c.char_start,
                char_end=c.char_end,
                collection_id=claim.collection_id,
                mime_type=claim.mime_type,
                tags=claim.tags,
            )
        )
    metrics |= {
        "pages": extracted.page_count,
        "ocr_pages": len(extracted.ocr_pages),
        "blocks": len(blocks),
        "chunks": len(chunks),
        "characters": len(result.text),
        "flagged_chunks": sum(1 for r in records if r.injection_flags),
    }
    return _Prepared(records, chunks, dense, sparse, extracted, metrics)


def _record(
    claim: _Claim, c: TextChunk, blocks: list[Any], hidden: dict[int, int], model_id: str
) -> ChunkRecord:
    confidences = [
        blocks[b].ocr_confidence for b in c.block_indices if blocks[b].ocr_confidence is not None
    ]
    return ChunkRecord(
        id=chunk_id(claim.document_id, claim.version, c.index),
        org_id=claim.org_id,
        workspace_id=claim.workspace_id,
        document_id=claim.document_id,
        document_version=claim.version,
        chunk_index=c.index,
        text=c.text,
        token_count=c.token_count,
        page_start=c.page_start,
        page_end=c.page_end,
        section_path=list(c.section_path),
        char_start=c.char_start,
        char_end=c.char_end,
        content_hash=hashlib.sha256(c.text.encode()).digest(),
        ocr_confidence=round(sum(confidences) / len(confidences), 4) if confidences else None,
        injection_flags=injection.screen(
            c.text, hidden_characters=sum(hidden.get(b, 0) for b in c.block_indices)
        ),
        embedding_model=model_id,
    )


async def _store_chunks(deps: IngestionDeps, claim: _Claim, records: list[ChunkRecord]) -> None:
    async with deps.session_factory() as db:
        await db.execute(
            delete(ChunkRecord).where(
                ChunkRecord.document_id == claim.document_id,
                ChunkRecord.document_version == claim.version,
            )
        )
        db.add_all(records)
        await db.commit()


async def _discard_version(deps: IngestionDeps, claim: _Claim) -> None:
    await deps.index.delete_document(claim.org_id, claim.document_id, version=claim.version)
    async with deps.session_factory() as db:
        await db.execute(
            delete(ChunkRecord).where(
                ChunkRecord.document_id == claim.document_id,
                ChunkRecord.document_version == claim.version,
            )
        )
        await db.commit()


async def _activate(
    deps: IngestionDeps, claim: _Claim, prepared: _Prepared, started: float
) -> JobOutcome:
    async with deps.session_factory() as db:
        doc = await db.get(
            Document, claim.document_id, with_for_update=True, populate_existing=True
        )
        job = await db.get(IngestionJob, claim.job_id, with_for_update=True, populate_existing=True)
        assert job is not None
        if doc is None or doc.deleted_at is not None or doc.status is DocumentStatus.DELETING:
            job.status, job.finished_at = JobStatus.CANCELLED, _now()
            await db.commit()
            outcome = JobOutcome.SKIPPED
        elif doc.latest_version != claim.version:
            job.status, job.finished_at, job.error_code = JobStatus.CANCELLED, _now(), "superseded"
            await db.commit()
            outcome = JobOutcome.SKIPPED
        else:
            # ACL/collection/tags may have changed while the job ran; the points were
            # written with the values from claim time, so re-apply the current ones.
            drift: dict[str, Any] = {}
            if (doc.acl_mode.value == "restricted") != claim.restricted:
                drift["restricted"] = doc.acl_mode.value == "restricted"
            if doc.collection_id != claim.collection_id:
                drift["collection_id"] = doc.collection_id
            if tuple(doc.tags) != claim.tags:
                drift["tags"] = tuple(doc.tags)
            if drift:
                await deps.index.update_document_payload(claim.org_id, claim.document_id, drift)
            doc.current_version = claim.version
            doc.status = DocumentStatus.INDEXED
            doc.page_count = prepared.extracted.page_count
            doc.metadata_ = {**doc.metadata_, "extracted": prepared.extracted.metadata}
            doc.error_code = doc.error_message = None
            job.status, job.finished_at, job.stage, job.progress = (
                JobStatus.SUCCEEDED,
                _now(),
                "done",
                1.0,
            )
            job.metrics = {
                **prepared.metrics,
                "total_ms": round((time.perf_counter() - started) * 1000),
            }
            await db.commit()
            return JobOutcome.SUCCEEDED
    await _discard_version(deps, claim)
    return outcome


async def _cleanup_previous_versions(deps: IngestionDeps, claim: _Claim) -> None:
    """Best effort: stale versions are already invisible (hydration filters on current_version)."""
    try:
        await deps.index.delete_document(
            claim.org_id, claim.document_id, below_version=claim.version
        )
        async with deps.session_factory() as db:
            await db.execute(
                delete(ChunkRecord).where(
                    ChunkRecord.document_id == claim.document_id,
                    ChunkRecord.document_version < claim.version,
                )
            )
            await db.commit()
    except Exception as exc:
        logger.warning(
            "previous_version_cleanup_failed",
            document_id=str(claim.document_id),
            error=type(exc).__name__,
        )


async def run_ingestion(job_id: uuid.UUID, deps: IngestionDeps) -> JobOutcome:
    claimed = await _claim(deps, job_id)
    if isinstance(claimed, JobOutcome):
        return claimed
    claim = claimed
    started = time.perf_counter()
    log = logger.bind(job_id=str(job_id), document_id=str(claim.document_id), attempt=claim.attempt)

    try:
        data = await deps.storage.get(claim.storage_key)
        prepared = await to_thread.run_sync(_prepare, deps, claim, data)
        await _set_stage(deps, claim.job_id, "index", 0.8)
        await _store_chunks(deps, claim, prepared.records)
        await deps.index.upsert(prepared.chunks, prepared.dense, prepared.sparse)
        outcome = await _activate(deps, claim, prepared, started)
    except IngestionError as exc:
        if exc.retryable and claim.attempt < deps.settings.max_ingest_attempts:
            return await _requeue(deps, claim, exc.code, exc.message, log)
        log.info("ingestion_failed", error_code=exc.code)
        async with deps.session_factory() as db:
            job = await db.get(IngestionJob, claim.job_id, with_for_update=True)
            doc = await db.get(Document, claim.document_id, with_for_update=True)
            if job is not None and doc is not None:
                await _fail(db, job, doc, exc.code, exc.message)
        return JobOutcome.FAILED
    except Exception as exc:  # infrastructure (storage, index, database) or an unexpected bug
        log.exception("ingestion_error", error=type(exc).__name__)
        if claim.attempt < deps.settings.max_ingest_attempts:
            return await _requeue(deps, claim, "transient", type(exc).__name__, log)
        async with deps.session_factory() as db:
            job = await db.get(IngestionJob, claim.job_id, with_for_update=True)
            doc = await db.get(Document, claim.document_id, with_for_update=True)
            if job is not None and doc is not None:
                await _fail(
                    db, job, doc, INTERNAL_ERROR, "Processing failed after several attempts"
                )
        return JobOutcome.FAILED

    if outcome is JobOutcome.SUCCEEDED:
        await _cleanup_previous_versions(deps, claim)
        log.info("ingestion_succeeded", **prepared.metrics)
    return outcome


async def _requeue(
    deps: IngestionDeps, claim: _Claim, code: str, detail: str, log: Any
) -> JobOutcome:
    async with deps.session_factory() as db:
        job = await db.get(IngestionJob, claim.job_id, with_for_update=True)
        if job is not None and job.status is JobStatus.RUNNING:
            job.status, job.error_code, job.error_detail = JobStatus.QUEUED, code, detail[:2000]
            await db.commit()
    log.warning("ingestion_retry_scheduled", error_code=code)
    return JobOutcome.RETRY
