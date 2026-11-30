from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any

from pydantic import BaseModel, StringConstraints

from app.db.models import AclMode, DocumentPermissionLevel, DocumentStatus, JobStatus
from app.services.documents import DocumentAction, DocumentView

Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
Tag = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]


class ProcessingOut(BaseModel):
    job_status: JobStatus
    version: int
    stage: str | None
    progress: float
    attempt: int
    error_code: str | None


class DocumentOut(BaseModel):
    id: uuid.UUID
    workspace_id: uuid.UUID
    collection_id: uuid.UUID | None
    title: str
    original_filename: str
    mime_type: str
    size_bytes: int
    page_count: int | None
    status: DocumentStatus
    processing: ProcessingOut | None
    acl_mode: AclMode
    tags: list[str]
    metadata: dict[str, Any]
    current_version: int
    error_code: str | None
    error_message: str | None
    permissions: list[DocumentAction]
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_view(cls, view: DocumentView) -> DocumentOut:
        d, job = view.document, view.job
        return cls(
            id=d.id,
            workspace_id=d.workspace_id,
            collection_id=d.collection_id,
            title=d.title,
            original_filename=d.original_filename,
            mime_type=d.mime_type,
            size_bytes=d.size_bytes,
            page_count=d.page_count,
            status=d.status,
            processing=ProcessingOut(
                job_status=job.status,
                version=job.document_version,
                stage=job.stage,
                progress=job.progress,
                attempt=job.attempt,
                error_code=job.error_code,
            )
            if job is not None
            else None,
            acl_mode=d.acl_mode,
            tags=list(d.tags),
            metadata=d.metadata_,
            current_version=d.current_version,
            error_code=d.error_code,
            error_message=d.error_message,
            permissions=sorted(view.actions),
            created_at=d.created_at,
            updated_at=d.updated_at,
        )


class DocumentPage(BaseModel):
    items: list[DocumentOut]
    next_cursor: str | None


class DocumentUpdate(BaseModel):
    title: Title | None = None
    collection_id: uuid.UUID | None = None
    tags: list[Tag] | None = None
    acl_mode: AclMode | None = None


class ChunkOut(BaseModel):
    chunk_index: int
    text: str
    page_start: int | None
    page_end: int | None
    section_path: list[str]
    char_start: int | None
    char_end: int | None
    token_count: int
    ocr_confidence: float | None
    injection_flags: list[str]


class DocumentContent(BaseModel):
    document_id: uuid.UUID
    version: int
    chunks: list[ChunkOut]


class GrantIn(BaseModel):
    permission: DocumentPermissionLevel


class GrantOut(BaseModel):
    user_id: uuid.UUID
    email: str
    full_name: str
    permission: DocumentPermissionLevel
    granted_at: datetime
