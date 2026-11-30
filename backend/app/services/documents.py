"""Document management.

Access rules (in addition to workspace roles, see app/services/authz.py)
-----------------------------------------------------------------------
``acl_mode = workspace``  every workspace member with READ can read it.
``acl_mode = restricted`` only users with an explicit grant (who must also still be
                          workspace members) can read it.

The uploader always receives a ``write`` grant, so they can manage access to their own
document (and keep access if it is restricted later).

VIEW (metadata)  READ access to the content, or MANAGE on the workspace
READ (content)   READ on the workspace AND (workspace-visible OR any grant)
WRITE            (WRITE on the workspace AND (workspace-visible OR write grant)) OR MANAGE
MANAGE_ACL       MANAGE on the workspace OR a write grant

MANAGE (workspace admins, org admins) can manage metadata, permissions and
deletion, but never implies reading content. Invisible documents are 404.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import and_, exists, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import (
    ConflictError,
    InvalidInputError,
    NotFoundError,
    PermissionDeniedError,
    ServiceUnavailableError,
    UnsupportedMediaTypeError,
)
from app.core.logging import get_logger
from app.db.models import (
    AclMode,
    ChunkRecord,
    Collection,
    Document,
    DocumentPermission,
    DocumentPermissionLevel,
    DocumentStatus,
    IngestionJob,
    JobStatus,
    User,
    WorkspaceMembership,
)
from app.ingestion.maintenance import storage_prefix
from app.ingestion.pipeline import pipeline_config
from app.ingestion.validation import UploadRejectedError, safe_display_name, sniff
from app.ports.storage import ObjectStorage
from app.ports.tasks import TaskQueue
from app.ports.vector_index import VectorIndex
from app.services import audit
from app.services.authz import (
    Principal,
    WorkspaceAccess,
    WorkspacePermission,
    authorize_workspace,
)
from app.services.pagination import decode_cursor, encode_cursor

logger = get_logger(__name__)


class DocumentAction(StrEnum):
    VIEW = "view"
    READ = "read"
    WRITE = "write"
    MANAGE_ACL = "manage_acl"


@dataclass(frozen=True, slots=True)
class DocumentAccess:
    document: Document
    workspace: WorkspaceAccess
    grant: DocumentPermissionLevel | None
    actions: frozenset[DocumentAction]


@dataclass(frozen=True, slots=True)
class DocumentView:
    document: Document
    job: IngestionJob | None
    actions: frozenset[DocumentAction]


@dataclass(frozen=True, slots=True)
class UploadedFile:
    path: str
    filename: str
    size: int
    sha256: bytes


def _actions(
    acl_mode: AclMode, perms: frozenset[WorkspacePermission], grant: DocumentPermissionLevel | None
) -> frozenset[DocumentAction]:
    workspace_visible = acl_mode is AclMode.WORKSPACE
    can_read = WorkspacePermission.READ in perms and (workspace_visible or grant is not None)
    manage = WorkspacePermission.MANAGE in perms
    actions: set[DocumentAction] = set()
    if can_read or manage:
        actions.add(DocumentAction.VIEW)
    if can_read:
        actions.add(DocumentAction.READ)
    if manage or (
        WorkspacePermission.WRITE in perms
        and (workspace_visible or grant is DocumentPermissionLevel.WRITE)
    ):
        actions.add(DocumentAction.WRITE)
    if manage or (grant is DocumentPermissionLevel.WRITE and WorkspacePermission.READ in perms):
        actions.add(DocumentAction.MANAGE_ACL)
    return frozenset(actions)


async def authorize_document(
    db: AsyncSession,
    principal: Principal,
    document_id: uuid.UUID,
    action: DocumentAction,
    *,
    for_update: bool = False,
) -> DocumentAccess:
    stmt = select(Document).where(
        Document.id == document_id,
        Document.org_id == principal.org_id,
        Document.deleted_at.is_(None),
    )
    if for_update:
        stmt = stmt.with_for_update()
    doc = (await db.execute(stmt)).scalar_one_or_none()
    if doc is None:
        raise NotFoundError("Document not found")
    try:
        ws_access = await authorize_workspace(
            db, principal, doc.workspace_id, None, allow_archived=True
        )
    except NotFoundError as exc:
        raise NotFoundError("Document not found") from exc
    grant = (
        await db.execute(
            select(DocumentPermission.permission).where(
                DocumentPermission.document_id == doc.id,
                DocumentPermission.user_id == principal.user_id,
            )
        )
    ).scalar_one_or_none()
    actions = _actions(doc.acl_mode, ws_access.permissions, grant)
    if DocumentAction.VIEW not in actions:
        raise NotFoundError("Document not found")
    if action not in actions:
        raise PermissionDeniedError(f"Document '{action.value}' permission required")
    if (
        action in (DocumentAction.WRITE, DocumentAction.MANAGE_ACL)
        and ws_access.workspace.archived_at
    ):
        raise ConflictError("Workspace is archived")
    return DocumentAccess(doc, ws_access, grant, actions)


async def _latest_jobs(db: AsyncSession, docs: list[Document]) -> dict[uuid.UUID, IngestionJob]:
    if not docs:
        return {}
    pairs = [(d.id, d.latest_version) for d in docs]
    rows = (
        await db.execute(
            select(IngestionJob).where(
                or_(
                    *[
                        and_(IngestionJob.document_id == i, IngestionJob.document_version == v)
                        for i, v in pairs
                    ]
                )
            )
        )
    ).scalars()
    return {job.document_id: job for job in rows}


async def _check_collection(
    db: AsyncSession, workspace_id: uuid.UUID, collection_id: uuid.UUID | None
) -> None:
    if collection_id is None:
        return
    collection = await db.get(Collection, collection_id)
    if collection is None or collection.workspace_id != workspace_id:
        raise InvalidInputError(
            "Collection not found in this workspace", details={"field": "collection_id"}
        )


def _normalise_tags(tags: list[str] | None) -> list[str]:
    cleaned = sorted({t.strip().lower() for t in tags or [] if t.strip()})
    if len(cleaned) > 50 or any(len(t) > 64 for t in cleaned):
        raise InvalidInputError("At most 50 tags of up to 64 characters are allowed")
    return cleaned


# --- Upload ----------------------------------------------------------------------------


async def upload_document(
    db: AsyncSession,
    principal: Principal,
    workspace_id: uuid.UUID,
    upload: UploadedFile,
    *,
    title: str | None,
    collection_id: uuid.UUID | None,
    tags: list[str] | None,
    acl_mode: AclMode,
    settings: Settings,
    storage: ObjectStorage,
    queue: TaskQueue,
    meta: audit.RequestMeta,
) -> DocumentView:
    await authorize_workspace(db, principal, workspace_id, WorkspacePermission.WRITE)
    await _check_collection(db, workspace_id, collection_id)
    filename = safe_display_name(upload.filename)
    clean_tags = _normalise_tags(tags)

    try:
        sniffed = sniff(
            upload.path,
            filename,
            docx_max_uncompressed_bytes=settings.docx_max_uncompressed_mb * 1024 * 1024,
            docx_max_ratio=settings.docx_max_compression_ratio,
        )
    except UploadRejectedError as exc:
        error = UnsupportedMediaTypeError if exc.unsupported else InvalidInputError
        raise error(exc.message, details={"error_code": exc.code}) from exc

    duplicate = (
        await db.execute(
            select(Document.id).where(
                Document.workspace_id == workspace_id,
                Document.sha256 == upload.sha256,
                Document.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if duplicate is not None:
        raise ConflictError(
            "An identical document already exists in this workspace",
            details={"duplicate_of": str(duplicate)},
        )

    document_id = uuid.uuid4()
    key = f"{storage_prefix(principal.org_id, document_id)}/original"
    await storage.put_file(key, upload.path, sniffed.mime_type)

    doc = Document(
        id=document_id,
        org_id=principal.org_id,
        workspace_id=workspace_id,
        collection_id=collection_id,
        title=(title or "").strip()[:300] or filename,
        original_filename=filename,
        mime_type=sniffed.mime_type,
        size_bytes=upload.size,
        sha256=upload.sha256,
        storage_key=key,
        current_version=0,
        latest_version=1,
        status=DocumentStatus.QUEUED,
        acl_mode=acl_mode,
        tags=clean_tags,
        uploaded_by=principal.user_id,
    )
    job = IngestionJob(
        org_id=principal.org_id,
        document_id=document_id,
        document_version=1,
        pipeline_config=pipeline_config(settings),
    )
    db.add(doc)
    db.add(job)
    db.add(_grant(doc, principal.user_id, DocumentPermissionLevel.WRITE, principal.user_id))
    audit.record(
        db,
        org_id=principal.org_id,
        action="document.upload",
        actor_user_id=principal.user_id,
        resource_type="document",
        resource_id=document_id,
        meta=meta,
        details={"filename": filename, "size": upload.size, "mime_type": sniffed.mime_type},
    )
    try:
        await db.commit()
    except IntegrityError as exc:  # concurrent upload of the same bytes won the race
        await db.rollback()
        await storage.delete_prefix(storage_prefix(principal.org_id, document_id))
        raise ConflictError("An identical document already exists in this workspace") from exc
    except BaseException:
        await storage.delete_prefix(storage_prefix(principal.org_id, document_id))
        raise

    _enqueue(lambda: queue.enqueue_ingest(job.id), "ingest", job.id)
    return DocumentView(
        doc, job, _actions(acl_mode, frozenset(WorkspacePermission), DocumentPermissionLevel.WRITE)
    )


def _enqueue(send: Any, kind: str, ident: uuid.UUID) -> None:
    """Enqueue after commit. If the broker is down the reconciler re-enqueues later."""
    try:
        send()
    except Exception as exc:
        logger.warning("enqueue_failed", kind=kind, id=str(ident), error=type(exc).__name__)


def _grant(
    doc: Document, user_id: uuid.UUID, level: DocumentPermissionLevel, granted_by: uuid.UUID
) -> DocumentPermission:
    return DocumentPermission(
        document_id=doc.id,
        user_id=user_id,
        org_id=doc.org_id,
        permission=level,
        granted_by=granted_by,
    )


# --- Read ------------------------------------------------------------------------------


async def list_documents(
    db: AsyncSession,
    principal: Principal,
    workspace_id: uuid.UUID,
    *,
    status: DocumentStatus | None,
    collection_id: uuid.UUID | None,
    tag: str | None,
    mime_type: str | None,
    query: str | None,
    limit: int,
    cursor: str | None,
) -> tuple[list[DocumentView], str | None]:
    access = await authorize_workspace(db, principal, workspace_id, None, allow_archived=True)
    perms = access.permissions
    stmt = select(Document).where(
        Document.workspace_id == workspace_id, Document.deleted_at.is_(None)
    )

    if WorkspacePermission.MANAGE not in perms:
        granted = exists().where(
            DocumentPermission.document_id == Document.id,
            DocumentPermission.user_id == principal.user_id,
        )
        stmt = stmt.where(or_(Document.acl_mode == AclMode.WORKSPACE, granted))
    if status is not None:
        stmt = stmt.where(Document.status == status)
    if collection_id is not None:
        stmt = stmt.where(Document.collection_id == collection_id)
    if tag:
        stmt = stmt.where(Document.tags.contains([tag.strip().lower()]))
    if mime_type:
        stmt = stmt.where(Document.mime_type == mime_type)
    if query:
        pattern = "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        stmt = stmt.where(
            or_(Document.title.ilike(pattern), Document.original_filename.ilike(pattern))
        )
    if cursor:
        created, doc_id = decode_cursor(cursor, 2)
        created_at = datetime.fromisoformat(str(created))
        stmt = stmt.where(
            or_(
                Document.created_at < created_at,
                and_(Document.created_at == created_at, Document.id < uuid.UUID(str(doc_id))),
            )
        )
    docs = list(
        (
            await db.execute(
                stmt.order_by(Document.created_at.desc(), Document.id.desc()).limit(limit + 1)
            )
        ).scalars()
    )
    next_cursor = (
        encode_cursor([docs[limit - 1].created_at.isoformat(), str(docs[limit - 1].id)])
        if len(docs) > limit
        else None
    )
    docs = docs[:limit]
    jobs = await _latest_jobs(db, docs)
    grants = {
        row.document_id: row.permission
        for row in (
            await db.execute(
                select(DocumentPermission).where(
                    DocumentPermission.user_id == principal.user_id,
                    DocumentPermission.document_id.in_([d.id for d in docs]),
                )
            )
        ).scalars()
    }
    views = [
        DocumentView(d, jobs.get(d.id), _actions(d.acl_mode, perms, grants.get(d.id))) for d in docs
    ]
    return views, next_cursor


async def get_document(
    db: AsyncSession, principal: Principal, document_id: uuid.UUID
) -> DocumentView:
    access = await authorize_document(db, principal, document_id, DocumentAction.VIEW)
    jobs = await _latest_jobs(db, [access.document])
    return DocumentView(access.document, jobs.get(document_id), access.actions)


# --- Update ----------------------------------------------------------------------------


async def update_document(
    db: AsyncSession,
    principal: Principal,
    document_id: uuid.UUID,
    changes: dict[str, Any],
    *,
    index: VectorIndex,
    meta: audit.RequestMeta,
) -> DocumentView:
    """``changes`` holds only the fields the client sent (``collection_id: None`` clears it)."""
    needs_acl = "acl_mode" in changes
    access = await authorize_document(
        db,
        principal,
        document_id,
        DocumentAction.MANAGE_ACL if needs_acl else DocumentAction.WRITE,
        for_update=True,
    )
    if needs_acl and len(changes) > 1 and DocumentAction.WRITE not in access.actions:
        raise PermissionDeniedError("Document 'write' permission required")
    doc = access.document
    index_fields: dict[str, Any] = {}

    if "title" in changes:
        title = str(changes["title"]).strip()
        if not title:
            raise InvalidInputError("Title must not be empty")
        doc.title = title[:300]
    if "collection_id" in changes and changes["collection_id"] != doc.collection_id:
        await _check_collection(db, doc.workspace_id, changes["collection_id"])
        doc.collection_id = changes["collection_id"]
        index_fields["collection_id"] = doc.collection_id
    if "tags" in changes:
        tags = _normalise_tags(changes["tags"])
        if tags != list(doc.tags):
            doc.tags = tags
            index_fields["tags"] = tuple(tags)
    if needs_acl and changes["acl_mode"] is not doc.acl_mode:
        new_mode: AclMode = changes["acl_mode"]
        doc.acl_mode = new_mode
        index_fields["restricted"] = new_mode is AclMode.RESTRICTED
        if new_mode is AclMode.RESTRICTED and access.grant is not DocumentPermissionLevel.WRITE:
            # The person restricting the document keeps access to it.
            await db.merge(
                _grant(doc, principal.user_id, DocumentPermissionLevel.WRITE, principal.user_id)
            )

    await db.flush()
    if index_fields and doc.current_version > 0:
        # Propagate before committing: if the index is unreachable the change is rolled
        # back rather than leaving the index with stale (possibly too permissive) ACLs.
        try:
            await index.update_document_payload(doc.org_id, doc.id, index_fields)
        except Exception as exc:
            await db.rollback()
            raise ServiceUnavailableError("Search index unavailable; please retry") from exc
    audit.record(
        db,
        org_id=principal.org_id,
        action="document.update",
        actor_user_id=principal.user_id,
        resource_type="document",
        resource_id=doc.id,
        meta=meta,
        details={"fields": sorted(changes), "acl_mode": doc.acl_mode.value},
    )
    await db.commit()
    return await get_document(db, principal, document_id)


async def delete_document(
    db: AsyncSession,
    principal: Principal,
    document_id: uuid.UUID,
    *,
    queue: TaskQueue,
    meta: audit.RequestMeta,
) -> None:
    access = await authorize_document(
        db, principal, document_id, DocumentAction.WRITE, for_update=True
    )
    doc = access.document
    doc.status = DocumentStatus.DELETING
    doc.deleted_at = datetime.now(UTC)  # invisible to retrieval and listings from now on
    audit.record(
        db,
        org_id=principal.org_id,
        action="document.delete",
        actor_user_id=principal.user_id,
        resource_type="document",
        resource_id=doc.id,
        meta=meta,
        details={"title": doc.title},
    )
    await db.commit()
    _enqueue(lambda: queue.enqueue_purge(doc.id), "purge", doc.id)


async def reindex_document(
    db: AsyncSession,
    principal: Principal,
    document_id: uuid.UUID,
    *,
    settings: Settings,
    queue: TaskQueue,
    meta: audit.RequestMeta,
) -> DocumentView:
    access = await authorize_document(
        db, principal, document_id, DocumentAction.WRITE, for_update=True
    )
    doc = access.document
    latest = (await _latest_jobs(db, [doc])).get(doc.id)
    if latest is not None and latest.status in (JobStatus.QUEUED, JobStatus.RUNNING):
        raise ConflictError("The document is already being processed")
    doc.latest_version += 1
    job = IngestionJob(
        org_id=doc.org_id,
        document_id=doc.id,
        document_version=doc.latest_version,
        pipeline_config=pipeline_config(settings),
    )
    db.add(job)
    if doc.current_version == 0:
        doc.status = DocumentStatus.QUEUED
    audit.record(
        db,
        org_id=principal.org_id,
        action="document.reindex",
        actor_user_id=principal.user_id,
        resource_type="document",
        resource_id=doc.id,
        meta=meta,
        details={"version": doc.latest_version},
    )
    await db.commit()
    _enqueue(lambda: queue.enqueue_ingest(job.id), "ingest", job.id)
    return DocumentView(doc, job, access.actions)


# --- Permissions -------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class GrantView:
    user: User
    grant: DocumentPermission


async def list_permissions(
    db: AsyncSession, principal: Principal, document_id: uuid.UUID
) -> list[GrantView]:
    await authorize_document(db, principal, document_id, DocumentAction.MANAGE_ACL)
    rows = (
        await db.execute(
            select(User, DocumentPermission)
            .join(DocumentPermission, DocumentPermission.user_id == User.id)
            .where(DocumentPermission.document_id == document_id)
            .order_by(User.full_name, User.id)
        )
    ).all()
    return [GrantView(u, g) for u, g in rows]


async def grant_permission(
    db: AsyncSession,
    principal: Principal,
    document_id: uuid.UUID,
    user_id: uuid.UUID,
    level: DocumentPermissionLevel,
    *,
    meta: audit.RequestMeta,
) -> GrantView:
    access = await authorize_document(db, principal, document_id, DocumentAction.MANAGE_ACL)
    doc = access.document
    user = await db.get(User, user_id)
    if user is None or user.org_id != principal.org_id or not user.is_active:
        raise NotFoundError("User not found")
    member = await db.get(WorkspaceMembership, (doc.workspace_id, user_id))
    if member is None:
        raise InvalidInputError("The user must be a member of the document's workspace")
    grant = await db.get(DocumentPermission, (doc.id, user_id))
    if grant is None:
        grant = _grant(doc, user_id, level, principal.user_id)
        db.add(grant)
    else:
        grant.permission, grant.granted_by = level, principal.user_id
    audit.record(
        db,
        org_id=principal.org_id,
        action="document.permission_grant",
        actor_user_id=principal.user_id,
        resource_type="document",
        resource_id=doc.id,
        meta=meta,
        details={"user_id": str(user_id), "permission": level.value},
    )
    await db.commit()
    return GrantView(user, grant)


async def revoke_permission(
    db: AsyncSession,
    principal: Principal,
    document_id: uuid.UUID,
    user_id: uuid.UUID,
    *,
    meta: audit.RequestMeta,
) -> None:
    access = await authorize_document(db, principal, document_id, DocumentAction.MANAGE_ACL)
    grant = await db.get(DocumentPermission, (access.document.id, user_id))
    if grant is None:
        raise NotFoundError("Permission not found")
    await db.delete(grant)
    audit.record(
        db,
        org_id=principal.org_id,
        action="document.permission_revoke",
        actor_user_id=principal.user_id,
        resource_type="document",
        resource_id=document_id,
        meta=meta,
        details={"user_id": str(user_id)},
    )
    await db.commit()


# --- Content -------------------------------------------------------------------------------


async def document_chunks(
    db: AsyncSession,
    principal: Principal,
    document_id: uuid.UUID,
    *,
    page: int | None,
    limit: int,
    offset: int,
) -> tuple[Document, list[ChunkRecord]]:
    access = await authorize_document(db, principal, document_id, DocumentAction.READ)
    doc = access.document
    stmt = select(ChunkRecord).where(
        ChunkRecord.document_id == doc.id, ChunkRecord.document_version == doc.current_version
    )
    if page is not None:
        stmt = stmt.where(ChunkRecord.page_start <= page, ChunkRecord.page_end >= page)
    stmt = stmt.order_by(ChunkRecord.chunk_index).offset(offset).limit(limit)
    return doc, list((await db.execute(stmt)).scalars())


@dataclass(frozen=True, slots=True)
class DownloadTarget:
    url: str | None
    data: bytes | None
    filename: str
    mime_type: str


async def download(
    db: AsyncSession,
    principal: Principal,
    document_id: uuid.UUID,
    *,
    storage: ObjectStorage,
    meta: audit.RequestMeta,
) -> DownloadTarget:
    access = await authorize_document(db, principal, document_id, DocumentAction.READ)
    doc = access.document
    audit.record(
        db,
        org_id=principal.org_id,
        action="document.download",
        actor_user_id=principal.user_id,
        resource_type="document",
        resource_id=doc.id,
        meta=meta,
    )
    await db.commit()
    url = await storage.download_url(doc.storage_key, filename=doc.original_filename, expires_s=60)
    if url is not None:
        return DownloadTarget(url, None, doc.original_filename, doc.mime_type)
    return DownloadTarget(
        None, await storage.get(doc.storage_key), doc.original_filename, doc.mime_type
    )
