"""Hydration: load chunk text for index candidates *through the authorisation predicate*.

This is the second, independent isolation layer (the first is the index filter).
A candidate that the index returned but this query rejects is logged as a security
event, unless it is merely a stale version of a document being re-indexed.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import and_, exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.db.models import (
    AclMode,
    ChunkRecord,
    Document,
    DocumentPermission,
    DocumentStatus,
    WorkspaceMembership,
)
from app.services.authz import Principal

logger = get_logger("nexadocs.security")


@dataclass(frozen=True, slots=True)
class HydratedChunk:
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    document_version: int
    workspace_id: uuid.UUID
    document_title: str
    original_filename: str
    mime_type: str
    chunk_index: int
    text: str
    page_start: int | None
    page_end: int | None
    section_path: tuple[str, ...]
    char_start: int | None
    char_end: int | None
    content_hash: bytes
    ocr_confidence: float | None
    injection_flags: tuple[str, ...]
    token_count: int


async def hydrate(
    db: AsyncSession, principal: Principal, chunk_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, HydratedChunk]:
    if not chunk_ids:
        return {}
    granted = exists().where(
        DocumentPermission.document_id == Document.id,
        DocumentPermission.user_id == principal.user_id,
    )
    rows = (
        await db.execute(
            select(ChunkRecord, Document.title, Document.original_filename, Document.mime_type)
            .join(
                Document,
                and_(
                    Document.id == ChunkRecord.document_id,
                    Document.current_version == ChunkRecord.document_version,
                    Document.status == DocumentStatus.INDEXED,
                    Document.deleted_at.is_(None),
                ),
            )
            .join(
                WorkspaceMembership,
                and_(
                    WorkspaceMembership.workspace_id == Document.workspace_id,
                    WorkspaceMembership.user_id == principal.user_id,
                ),
            )
            .where(
                ChunkRecord.id.in_(list(chunk_ids)),
                Document.org_id == principal.org_id,
                or_(Document.acl_mode == AclMode.WORKSPACE, granted),
            )
        )
    ).all()
    result = {
        c.id: HydratedChunk(
            chunk_id=c.id,
            document_id=c.document_id,
            document_version=c.document_version,
            workspace_id=c.workspace_id,
            document_title=title,
            original_filename=filename,
            mime_type=mime,
            chunk_index=c.chunk_index,
            text=c.text,
            page_start=c.page_start,
            page_end=c.page_end,
            section_path=tuple(c.section_path),
            char_start=c.char_start,
            char_end=c.char_end,
            content_hash=c.content_hash,
            ocr_confidence=c.ocr_confidence,
            injection_flags=tuple(c.injection_flags),
            token_count=c.token_count,
        )
        for c, title, filename, mime in rows
    }
    dropped = [cid for cid in chunk_ids if cid not in result]
    if dropped:
        await _report_dropped(db, principal, dropped)
    return result


async def _report_dropped(db: AsyncSession, principal: Principal, dropped: list[uuid.UUID]) -> None:
    """Stale versions (re-index in progress, purge pending) are expected; anything else
    means the index returned a chunk the caller may not see -> security event."""
    stale = set(
        (
            await db.execute(
                select(ChunkRecord.id)
                .join(Document, Document.id == ChunkRecord.document_id)
                .where(
                    ChunkRecord.id.in_(dropped),
                    Document.org_id == principal.org_id,
                    or_(
                        Document.current_version != ChunkRecord.document_version,
                        Document.deleted_at.is_not(None),
                        Document.status != DocumentStatus.INDEXED,
                    ),
                )
            )
        ).scalars()
    )
    suspicious = [str(c) for c in dropped if c not in stale]
    if suspicious:
        logger.warning(
            "security.hydration_rejected_candidates",
            user_id=str(principal.user_id),
            org_id=str(principal.org_id),
            chunk_ids=suspicious[:50],
            count=len(suspicious),
        )
