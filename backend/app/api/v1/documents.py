from __future__ import annotations

import asyncio
import hashlib
import json
import os
import tempfile
import uuid
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, File, Form, Query, Request, Response, UploadFile, status
from fastapi.responses import RedirectResponse, StreamingResponse

from app.adapters.storage import content_disposition
from app.api.deps import CurrentUser, DbDep, MetaDep, SettingsDep
from app.core.errors import InvalidInputError, PayloadTooLargeError
from app.db.models import AclMode, DocumentStatus, JobStatus
from app.ports.storage import ObjectStorage
from app.ports.tasks import TaskQueue
from app.ports.vector_index import VectorIndex
from app.schemas.documents import (
    ChunkOut,
    DocumentContent,
    DocumentOut,
    DocumentPage,
    DocumentUpdate,
    GrantIn,
    GrantOut,
)
from app.services import documents as doc_service
from app.services.pagination import MAX_PAGE_SIZE

router = APIRouter(tags=["documents"])

COPY_BLOCK = 1024 * 1024
EVENT_POLL_SECONDS = 1.0
EVENT_MAX_SECONDS = 600
HEARTBEAT_EVERY = 15


def _storage(request: Request) -> ObjectStorage:
    storage: ObjectStorage = request.app.state.storage
    return storage


def _queue(request: Request) -> TaskQueue:
    queue: TaskQueue = request.app.state.task_queue
    return queue


def _index(request: Request) -> VectorIndex:
    index: VectorIndex = request.app.state.vector_index
    return index


async def _spool(file: UploadFile, max_bytes: int) -> doc_service.UploadedFile:
    """Copy the upload to a private temp file, hashing it and enforcing the size cap."""
    digest = hashlib.sha256()
    size = 0
    fd, path = tempfile.mkstemp(prefix="nexa-upload-")
    try:
        with os.fdopen(fd, "wb") as out:
            while block := await file.read(COPY_BLOCK):
                size += len(block)
                if size > max_bytes:
                    raise PayloadTooLargeError(
                        f"File exceeds the {max_bytes // (1024 * 1024)} MB limit"
                    )
                digest.update(block)
                out.write(block)
    except BaseException:
        os.unlink(path)
        raise
    if size == 0:
        os.unlink(path)
        raise InvalidInputError("The file is empty", details={"error_code": "corrupt_file"})
    return doc_service.UploadedFile(path, file.filename or "", size, digest.digest())


@router.post(
    "/workspaces/{workspace_id}/documents",
    response_model=DocumentOut,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Upload a document (processed asynchronously)",
)
async def upload_document(
    workspace_id: uuid.UUID,
    request: Request,
    principal: CurrentUser,
    db: DbDep,
    settings: SettingsDep,
    meta: MetaDep,
    file: Annotated[UploadFile, File(description="PDF, DOCX, TXT, MD or CSV")],
    title: Annotated[str | None, Form(max_length=300)] = None,
    collection_id: Annotated[uuid.UUID | None, Form()] = None,
    tags: Annotated[list[str] | None, Form()] = None,
    acl_mode: Annotated[AclMode, Form()] = AclMode.WORKSPACE,
) -> DocumentOut:
    upload = await _spool(file, settings.max_upload_bytes)
    try:
        view = await doc_service.upload_document(
            db,
            principal,
            workspace_id,
            upload,
            title=title,
            collection_id=collection_id,
            tags=tags,
            acl_mode=acl_mode,
            settings=settings,
            storage=_storage(request),
            queue=_queue(request),
            meta=meta,
        )
    finally:
        os.unlink(upload.path)
    return DocumentOut.from_view(view)


@router.get("/workspaces/{workspace_id}/documents", response_model=DocumentPage)
async def list_documents(
    workspace_id: uuid.UUID,
    principal: CurrentUser,
    db: DbDep,
    status_filter: Annotated[DocumentStatus | None, Query(alias="status")] = None,
    collection_id: uuid.UUID | None = None,
    tag: Annotated[str | None, Query(max_length=64)] = None,
    mime_type: Annotated[str | None, Query(max_length=120)] = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = 50,
    cursor: str | None = None,
) -> DocumentPage:
    views, next_cursor = await doc_service.list_documents(
        db,
        principal,
        workspace_id,
        status=status_filter,
        collection_id=collection_id,
        tag=tag,
        mime_type=mime_type,
        query=q,
        limit=limit,
        cursor=cursor,
    )
    return DocumentPage(items=[DocumentOut.from_view(v) for v in views], next_cursor=next_cursor)


@router.get("/documents/{document_id}", response_model=DocumentOut)
async def get_document(document_id: uuid.UUID, principal: CurrentUser, db: DbDep) -> DocumentOut:
    return DocumentOut.from_view(await doc_service.get_document(db, principal, document_id))


@router.patch("/documents/{document_id}", response_model=DocumentOut)
async def update_document(
    document_id: uuid.UUID,
    body: DocumentUpdate,
    request: Request,
    principal: CurrentUser,
    db: DbDep,
    meta: MetaDep,
) -> DocumentOut:
    changes = {name: getattr(body, name) for name in body.model_fields_set}
    if not changes:
        raise InvalidInputError("No changes supplied")
    if "acl_mode" in changes and changes["acl_mode"] is None:
        raise InvalidInputError("acl_mode cannot be null")
    view = await doc_service.update_document(
        db, principal, document_id, changes, index=_index(request), meta=meta
    )
    return DocumentOut.from_view(view)


@router.delete("/documents/{document_id}", status_code=status.HTTP_202_ACCEPTED)
async def delete_document(
    document_id: uuid.UUID, request: Request, principal: CurrentUser, db: DbDep, meta: MetaDep
) -> Response:
    await doc_service.delete_document(db, principal, document_id, queue=_queue(request), meta=meta)
    return Response(status_code=status.HTTP_202_ACCEPTED)


@router.post(
    "/documents/{document_id}/reindex",
    response_model=DocumentOut,
    status_code=status.HTTP_202_ACCEPTED,
)
async def reindex_document(
    document_id: uuid.UUID,
    request: Request,
    principal: CurrentUser,
    db: DbDep,
    settings: SettingsDep,
    meta: MetaDep,
) -> DocumentOut:
    view = await doc_service.reindex_document(
        db, principal, document_id, settings=settings, queue=_queue(request), meta=meta
    )
    return DocumentOut.from_view(view)


@router.get(
    "/documents/{document_id}/content", response_model=DocumentContent, summary="Indexed chunks"
)
async def document_content(
    document_id: uuid.UUID,
    principal: CurrentUser,
    db: DbDep,
    page: Annotated[int | None, Query(ge=1)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> DocumentContent:
    doc, chunks = await doc_service.document_chunks(
        db, principal, document_id, page=page, limit=limit, offset=offset
    )
    return DocumentContent(
        document_id=doc.id,
        version=doc.current_version,
        chunks=[
            ChunkOut(
                chunk_index=c.chunk_index,
                text=c.text,
                page_start=c.page_start,
                page_end=c.page_end,
                section_path=list(c.section_path),
                char_start=c.char_start,
                char_end=c.char_end,
                token_count=c.token_count,
                ocr_confidence=c.ocr_confidence,
                injection_flags=list(c.injection_flags),
            )
            for c in chunks
        ],
    )


@router.get("/documents/{document_id}/download", summary="Download the original file")
async def download_document(
    document_id: uuid.UUID, request: Request, principal: CurrentUser, db: DbDep, meta: MetaDep
) -> Response:
    target = await doc_service.download(
        db, principal, document_id, storage=_storage(request), meta=meta
    )
    if target.url is not None:
        return RedirectResponse(target.url, status_code=status.HTTP_302_FOUND)
    assert target.data is not None
    return Response(
        content=target.data,
        # Always served as a download, never rendered inline from our origin.
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": content_disposition(target.filename),
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )


@router.get("/documents/{document_id}/permissions", response_model=list[GrantOut])
async def list_permissions(
    document_id: uuid.UUID, principal: CurrentUser, db: DbDep
) -> list[GrantOut]:
    grants = await doc_service.list_permissions(db, principal, document_id)
    return [
        GrantOut(
            user_id=g.user.id,
            email=g.user.email,
            full_name=g.user.full_name,
            permission=g.grant.permission,
            granted_at=g.grant.created_at,
        )
        for g in grants
    ]


@router.put("/documents/{document_id}/permissions/{user_id}", response_model=GrantOut)
async def grant_permission(
    document_id: uuid.UUID,
    user_id: uuid.UUID,
    body: GrantIn,
    principal: CurrentUser,
    db: DbDep,
    meta: MetaDep,
) -> GrantOut:
    g = await doc_service.grant_permission(
        db, principal, document_id, user_id, body.permission, meta=meta
    )
    return GrantOut(
        user_id=g.user.id,
        email=g.user.email,
        full_name=g.user.full_name,
        permission=g.grant.permission,
        granted_at=g.grant.created_at,
    )


@router.delete(
    "/documents/{document_id}/permissions/{user_id}", status_code=status.HTTP_204_NO_CONTENT
)
async def revoke_permission(
    document_id: uuid.UUID, user_id: uuid.UUID, principal: CurrentUser, db: DbDep, meta: MetaDep
) -> Response:
    await doc_service.revoke_permission(db, principal, document_id, user_id, meta=meta)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/documents/{document_id}/events", summary="Server-sent processing status events")
async def document_events(
    document_id: uuid.UUID, request: Request, principal: CurrentUser, db: DbDep
) -> StreamingResponse:
    await doc_service.get_document(db, principal, document_id)  # authorise once, up front
    factory = request.app.state.session_factory

    async def events() -> AsyncIterator[str]:
        last: str | None = None
        elapsed = 0.0
        since_beat = 0.0
        while elapsed < EVENT_MAX_SECONDS:
            if await request.is_disconnected():
                return
            async with factory() as session:
                try:
                    view = await doc_service.get_document(session, principal, document_id)
                except Exception:  # deleted or access revoked meanwhile
                    yield "event: gone\ndata: {}\n\n"
                    return
            payload = DocumentOut.from_view(view).model_dump(mode="json")
            snapshot = json.dumps(
                {
                    "status": payload["status"],
                    "processing": payload["processing"],
                    "error_code": payload["error_code"],
                }
            )
            if snapshot != last:
                yield f"event: status\ndata: {snapshot}\n\n"
                last = snapshot
                since_beat = 0.0
            job = view.job
            if job is None or job.status in (
                JobStatus.SUCCEEDED,
                JobStatus.FAILED,
                JobStatus.CANCELLED,
            ):
                yield "event: done\ndata: {}\n\n"
                return
            if since_beat >= HEARTBEAT_EVERY:
                yield ": keep-alive\n\n"
                since_beat = 0.0
            await asyncio.sleep(EVENT_POLL_SECONDS)
            elapsed += EVENT_POLL_SECONDS
            since_beat += EVENT_POLL_SECONDS

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )
