"""Builds the caller's AccessScope from PostgreSQL (the source of truth for ACLs)."""

from __future__ import annotations

import uuid
from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Document, DocumentPermission, WorkspaceMembership
from app.domain.retrieval import AccessScope
from app.services.authz import Principal


async def build_access_scope(
    db: AsyncSession, principal: Principal, *, workspace_ids: Iterable[uuid.UUID] | None = None
) -> AccessScope | None:
    """Workspaces the caller can READ (any membership role; org admins get no implicit
    read access), optionally intersected with ``workspace_ids`` from the request.

    Returns None when nothing is readable, so callers return empty results instead of
    constructing a scope (which refuses to be empty).
    """
    readable = set(
        (
            await db.execute(
                select(WorkspaceMembership.workspace_id).where(
                    WorkspaceMembership.user_id == principal.user_id,
                    WorkspaceMembership.org_id == principal.org_id,
                )
            )
        ).scalars()
    )
    if workspace_ids is not None:
        readable &= set(workspace_ids)  # client input can only narrow the scope
    if not readable:
        return None
    granted = set(
        (
            await db.execute(
                select(DocumentPermission.document_id)
                .join(Document, Document.id == DocumentPermission.document_id)
                .where(
                    DocumentPermission.user_id == principal.user_id,
                    Document.org_id == principal.org_id,
                    Document.workspace_id.in_(readable),
                    Document.deleted_at.is_(None),
                )
            )
        ).scalars()
    )
    return AccessScope(
        org_id=principal.org_id,
        user_id=principal.user_id,
        workspace_ids=frozenset(readable),
        restricted_document_ids=frozenset(granted),
    )
