"""Index the evaluation corpus through the real upload service and ingestion pipeline.

Each ingestion variant (embedding model x chunking) gets its own organisation in
PostgreSQL and its own Qdrant collection prefix, keyed by a hash of the variant and the
dataset content, so variants never mix and unchanged variants are reused across runs.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import asdict, dataclass
from functools import cache
from pathlib import Path
from typing import Any

from qdrant_client import AsyncQdrantClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.adapters.qdrant_index import QdrantVectorIndex, collection_name
from app.adapters.storage import LocalFileStorage
from app.core.config import Settings
from app.db.models import (
    AclMode,
    ChunkRecord,
    Document,
    DocumentStatus,
    Organization,
    OrgRole,
    User,
    Workspace,
    WorkspaceMembership,
    WorkspaceRole,
)
from app.ingestion.pipeline import IngestionDeps, JobOutcome, run_ingestion
from app.services import audit
from app.services import documents as doc_service
from app.services.authz import Principal
from app.workers.queue import RecordingTaskQueue
from evaluation.dataset import Dataset


@dataclass(frozen=True)
class IngestVariant:
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    chunking: str = "structure"
    chunk_size: int = 448
    overlap: int = 64

    def key(self, dataset: Dataset) -> str:
        raw = json.dumps({**asdict(self), "dataset": dataset.content_hash}, sort_keys=True)
        return hashlib.sha256(raw.encode()).hexdigest()[:12]

    def settings(self, base: Settings, key: str, workdir: Path) -> Settings:
        return base.model_copy(
            update={
                "embedding_model": self.embedding_model,
                "chunking_strategy": self.chunking,
                "chunk_size_tokens": self.chunk_size,
                "chunk_overlap_tokens": self.overlap,
                "qdrant_collection_prefix": f"eval_{key}",
                "local_storage_path": str(workdir / "storage" / key),
            }
        )


@dataclass
class IndexedChunk:
    chunk_id: str
    doc: str
    start: int
    end: int
    text: str


@dataclass
class IndexedCorpus:
    key: str
    variant: IngestVariant
    principal: Principal
    workspace_id: uuid.UUID
    settings: Settings
    doc_names: dict[uuid.UUID, str]
    chunks: dict[str, list[IndexedChunk]]  # by document name
    ingestion_metrics: dict[str, Any]

    def document_text(self, name: str) -> str:
        """Reconstruct the cleaned document text from its chunks (chunks are exact slices)."""
        chunks = self.chunks.get(name, [])
        if not chunks:
            return ""
        buffer = [" "] * max(c.end for c in chunks)
        for c in chunks:
            buffer[c.start : c.end] = list(c.text)
        return "".join(buffer)


@cache
def models_for(embedding_model: str, cache_dir: str | None) -> tuple[Any, Any, Any]:
    from app.adapters.embeddings import FastEmbedDense, FastEmbedSparse, HuggingFaceTokenCounter

    return (
        FastEmbedDense(embedding_model, cache_dir=cache_dir),
        FastEmbedSparse("Qdrant/bm25", cache_dir=cache_dir),
        HuggingFaceTokenCounter(embedding_model),
    )


def vector_index(settings: Settings, dimension: int | None) -> QdrantVectorIndex:
    client = AsyncQdrantClient(
        url=settings.qdrant_url,
        api_key=settings.qdrant_api_key.get_secret_value() if settings.qdrant_api_key else None,
        timeout=60,
    )
    return QdrantVectorIndex(
        client,
        collection=collection_name(settings.qdrant_collection_prefix, settings.embedding_model),
        dense_dimension=dimension,
    )


async def ensure_indexed(
    factory: async_sessionmaker[AsyncSession],
    base_settings: Settings,
    dataset: Dataset,
    files: dict[str, Path],
    variant: IngestVariant,
    workdir: Path,
    *,
    log: Any = print,
) -> IndexedCorpus:
    key = variant.key(dataset)
    settings = variant.settings(base_settings, key, workdir)
    dense, sparse, counter = models_for(variant.embedding_model, settings.model_cache_dir)
    index = vector_index(settings, dense.dimension)
    slug = f"eval-{key}"

    async with factory() as db:
        org = (
            await db.execute(select(Organization).where(Organization.slug == slug))
        ).scalar_one_or_none()
        if org is not None and await _complete(db, org.id, len(files)):
            log(f"  reusing index {slug}")
        else:
            if org is not None:
                await db.execute(delete(Organization).where(Organization.id == org.id))
                await db.commit()
            if await index._client.collection_exists(index.collection):
                await index._client.delete_collection(index.collection)
            await index.ensure_ready()
            await _ingest(
                db,
                factory,
                settings,
                slug,
                files,
                IngestionDeps(
                    settings=settings,
                    session_factory=factory,
                    storage=LocalFileStorage(settings.local_storage_path),
                    embedder=dense,
                    sparse=sparse,
                    counter=counter,
                    index=index,
                ),
                log,
            )
            org = (
                await db.execute(select(Organization).where(Organization.slug == slug))
            ).scalar_one()
        corpus = await _load(db, org.id, key, variant, settings)
    await index._client.close()
    return corpus


async def _complete(db: AsyncSession, org_id: uuid.UUID, expected: int) -> bool:
    docs = list(
        (await db.execute(select(Document.status).where(Document.org_id == org_id))).scalars()
    )
    return len(docs) == expected and all(s is DocumentStatus.INDEXED for s in docs)


async def _ingest(
    db: AsyncSession,
    factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    slug: str,
    files: dict[str, Path],
    deps: IngestionDeps,
    log: Any,
) -> None:
    org = Organization(name=slug, slug=slug, settings={"evaluation": True})
    db.add(org)
    await db.flush()
    user = User(
        org_id=org.id,
        email=f"{slug}@evaluation.invalid",
        full_name="Evaluation runner",
        org_role=OrgRole.OWNER,
    )
    workspace = Workspace(org_id=org.id, name="corpus")
    db.add_all([user, workspace])
    await db.flush()
    db.add(
        WorkspaceMembership(
            workspace_id=workspace.id, user_id=user.id, org_id=org.id, role=WorkspaceRole.ADMIN
        )
    )
    await db.commit()
    principal = Principal(user_id=user.id, org_id=org.id, org_role=OrgRole.OWNER, email=user.email)
    queue = RecordingTaskQueue()
    meta = audit.RequestMeta(ip=None, user_agent="evaluation")
    for name, path in sorted(files.items()):
        data = path.read_bytes()
        upload = doc_service.UploadedFile(str(path), name, len(data), hashlib.sha256(data).digest())
        await doc_service.upload_document(
            db,
            principal,
            workspace.id,
            upload,
            title=name,
            collection_id=None,
            tags=None,
            acl_mode=AclMode.WORKSPACE,
            settings=settings,
            storage=deps.storage,
            queue=queue,
            meta=meta,
        )
    outcomes = [await run_ingestion(job_id, deps) for job_id in queue.ingest]
    failed = sum(o is not JobOutcome.SUCCEEDED for o in outcomes)
    log(f"  ingested {len(outcomes) - failed}/{len(outcomes)} documents into {slug}")
    if failed:
        raise RuntimeError(f"{failed} documents failed to ingest")


async def _load(
    db: AsyncSession, org_id: uuid.UUID, key: str, variant: IngestVariant, settings: Settings
) -> IndexedCorpus:
    user = (await db.execute(select(User).where(User.org_id == org_id))).scalar_one()
    workspace = (await db.execute(select(Workspace).where(Workspace.org_id == org_id))).scalar_one()
    docs = list((await db.execute(select(Document).where(Document.org_id == org_id))).scalars())
    names = {d.id: d.original_filename for d in docs}
    rows = (
        await db.execute(
            select(ChunkRecord)
            .join(
                Document,
                (Document.id == ChunkRecord.document_id)
                & (Document.current_version == ChunkRecord.document_version),
            )
            .where(Document.org_id == org_id)
            .order_by(ChunkRecord.document_id, ChunkRecord.chunk_index)
        )
    ).scalars()
    chunks: dict[str, list[IndexedChunk]] = {}
    for c in rows:
        chunks.setdefault(names[c.document_id], []).append(
            IndexedChunk(
                str(c.id), names[c.document_id], c.char_start or 0, c.char_end or 0, c.text
            )
        )
    jobs_metrics = {"documents": len(docs), "chunks": sum(len(v) for v in chunks.values())}
    principal = Principal(user_id=user.id, org_id=org_id, org_role=user.org_role, email=user.email)
    return IndexedCorpus(
        key, variant, principal, workspace.id, settings, names, chunks, jobs_metrics
    )


async def drop_all_eval_indexes(
    factory: async_sessionmaker[AsyncSession], base_settings: Settings
) -> int:
    async with factory() as db:
        orgs = list(
            (
                await db.execute(select(Organization).where(Organization.slug.like("eval-%")))
            ).scalars()
        )
        for org in orgs:
            await db.execute(delete(Organization).where(Organization.id == org.id))
        await db.commit()
    client = vector_index(base_settings, None)._client
    for c in (await client.get_collections()).collections:
        if c.name.startswith("eval_"):
            await client.delete_collection(c.name)
    await client.close()
    return len(orgs)
