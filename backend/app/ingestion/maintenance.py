"""Document purge and the periodic reconciler."""

from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.logging import get_logger
from app.db.models import ChunkRecord, Document, DocumentStatus, IngestionJob, JobStatus
from app.ports.storage import ObjectStorage
from app.ports.tasks import TaskQueue
from app.ports.vector_index import VectorIndex
from app.services import audit

logger = get_logger(__name__)

STALE_QUEUED_AFTER = timedelta(minutes=10)
STALE_DELETING_AFTER = timedelta(minutes=5)


def storage_prefix(org_id: uuid.UUID, document_id: uuid.UUID) -> str:
    return f"{org_id}/{document_id}"


async def run_purge(
    document_id: uuid.UUID,
    *,
    session_factory: async_sessionmaker[AsyncSession],
    index: VectorIndex,
    storage: ObjectStorage,
) -> bool:
    """Remove every trace of a soft-deleted document. Idempotent."""
    factory = session_factory
    async with factory() as db:
        doc = await db.get(Document, document_id)
        if doc is None:
            return False
        if doc.deleted_at is None:  # safety: never purge a live document
            logger.warning("purge_refused_live_document", document_id=str(document_id))
            return False
        org_id = doc.org_id

    # Order matters: vectors first (retrieval), then text, then the file, then the row.
    await index.delete_document(org_id, document_id)
    async with factory() as db:
        await db.execute(delete(ChunkRecord).where(ChunkRecord.document_id == document_id))
        await db.commit()
    removed = await storage.delete_prefix(storage_prefix(org_id, document_id))
    async with factory() as db:
        doc = await db.get(Document, document_id, with_for_update=True)
        if doc is not None:
            audit.record(
                db,
                org_id=org_id,
                action="document.purge",
                actor_user_id=None,
                resource_type="document",
                resource_id=document_id,
                details={"objects_removed": removed, "title": doc.title},
            )
            await db.delete(doc)  # cascades to jobs and permissions
            await db.commit()
    logger.info("document_purged", document_id=str(document_id))
    return True


@dataclass(frozen=True, slots=True)
class ReconcileReport:
    requeued_jobs: int
    expired_leases: int
    purges_retried: int


async def reconcile(
    *,
    session_factory: async_sessionmaker[AsyncSession],
    queue: TaskQueue,
    lease_seconds: int,
    now: datetime | None = None,
) -> ReconcileReport:
    """Recover from lost task messages and crashed workers."""
    now = now or datetime.now(UTC)
    factory = session_factory
    async with factory() as db:
        expired = list(
            (
                await db.execute(
                    select(IngestionJob)
                    .where(
                        IngestionJob.status == JobStatus.RUNNING,
                        IngestionJob.started_at < now - timedelta(seconds=lease_seconds),
                    )
                    .with_for_update(skip_locked=True)
                )
            ).scalars()
        )
        for job in expired:
            job.status, job.error_code = JobStatus.QUEUED, "lease_expired"
        stale = list(
            (
                await db.execute(
                    select(IngestionJob.id).where(
                        IngestionJob.status == JobStatus.QUEUED,
                        IngestionJob.created_at < now - STALE_QUEUED_AFTER,
                    )
                )
            ).scalars()
        )
        deleting = list(
            (
                await db.execute(
                    select(Document.id).where(
                        Document.status == DocumentStatus.DELETING,
                        Document.deleted_at < now - STALE_DELETING_AFTER,
                    )
                )
            ).scalars()
        )
        await db.commit()

    job_ids = {j.id for j in expired} | set(stale)
    for job_id in job_ids:
        queue.enqueue_ingest(job_id)
    for document_id in deleting:
        queue.enqueue_purge(document_id)
    report = ReconcileReport(len(job_ids), len(expired), len(deleting))
    if job_ids or deleting:
        logger.info("reconcile", **asdict(report))
    return report
