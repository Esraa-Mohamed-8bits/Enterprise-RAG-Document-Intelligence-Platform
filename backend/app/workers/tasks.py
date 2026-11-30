"""Celery tasks. Each task runs its async body with ``asyncio.run`` and a fresh,
pool-less database engine (engines are bound to an event loop). ML models are
loaded once per worker process and reused."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from functools import cache
from typing import Any

from celery import Task
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.db.engine import to_async_dsn
from app.db.session import make_session_factory
from app.ingestion.maintenance import reconcile, run_purge
from app.ingestion.pipeline import IngestionDeps, JobOutcome, run_ingestion
from app.wiring import build_storage, build_vector_index
from app.workers.celery_app import celery_app
from app.workers.config import INGEST_TASK, PURGE_TASK, RECONCILE_TASK
from app.workers.queue import CeleryTaskQueue

logger = get_logger(__name__)
RETRY_COUNTDOWNS = (10, 60, 300)


def _models(settings: Settings) -> tuple[Any, Any, Any]:
    return _load_models(
        settings.embedding_model,
        settings.sparse_model,
        settings.model_cache_dir,
        settings.embedding_batch_size,
    )


@cache
def _load_models(
    embedding_model: str, sparse_model: str, cache_dir: str | None, batch_size: int
) -> tuple[Any, Any, Any]:
    """Loaded once per worker process (keyed by model ids)."""
    from app.adapters.embeddings import FastEmbedDense, FastEmbedSparse, HuggingFaceTokenCounter

    dense = FastEmbedDense(embedding_model, cache_dir=cache_dir, batch_size=batch_size)
    sparse = FastEmbedSparse(sparse_model, cache_dir=cache_dir)
    return dense, sparse, HuggingFaceTokenCounter(embedding_model)


def _run[T](body: Callable[[AsyncEngine, Settings], Awaitable[T]]) -> T:
    settings = get_settings()

    async def main() -> T:
        engine = create_async_engine(
            to_async_dsn(settings.database_url.get_secret_value()), poolclass=NullPool
        )
        try:
            return await body(engine, settings)
        finally:
            await engine.dispose()

    return asyncio.run(main())


@celery_app.task(name=INGEST_TASK, bind=True, max_retries=len(RETRY_COUNTDOWNS))
def ingest_document(self: Task, job_id: str) -> str:
    async def body(engine: AsyncEngine, settings: Settings) -> JobOutcome:
        dense, sparse, counter = _models(settings)
        index = build_vector_index(settings, dense_dimension=dense.dimension)
        await index.ensure_ready()
        deps = IngestionDeps(
            settings=settings,
            session_factory=make_session_factory(engine),
            storage=build_storage(settings),
            embedder=dense,
            sparse=sparse,
            counter=counter,
            index=index,
        )
        return await run_ingestion(uuid.UUID(job_id), deps)

    outcome = _run(body)
    if outcome is JobOutcome.RETRY:
        countdown = RETRY_COUNTDOWNS[min(self.request.retries, len(RETRY_COUNTDOWNS) - 1)]
        raise self.retry(countdown=countdown)
    return outcome.value


@celery_app.task(name=PURGE_TASK)
def purge_document(document_id: str) -> bool:
    async def body(engine: AsyncEngine, settings: Settings) -> bool:
        return await run_purge(
            uuid.UUID(document_id),
            session_factory=make_session_factory(engine),
            index=build_vector_index(settings, dense_dimension=None),
            storage=build_storage(settings),
        )

    return _run(body)


@celery_app.task(name=RECONCILE_TASK)
def reconcile_task() -> dict[str, int]:
    async def body(engine: AsyncEngine, settings: Settings) -> dict[str, int]:
        report = await reconcile(
            session_factory=make_session_factory(engine),
            queue=CeleryTaskQueue(celery_app),
            lease_seconds=settings.job_lease_seconds,
        )
        return asdict(report)

    return _run(body)
