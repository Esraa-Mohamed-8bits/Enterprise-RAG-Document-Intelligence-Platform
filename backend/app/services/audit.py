"""Append-only audit trail. Entries are written in the caller's transaction so an
action and its audit record commit (or roll back) together."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.request_context import get_request_id
from app.db.models import AuditLog


@dataclass(frozen=True, slots=True)
class RequestMeta:
    ip: str | None
    user_agent: str | None


def record(
    db: AsyncSession,
    *,
    org_id: uuid.UUID,
    action: str,
    actor_user_id: uuid.UUID | None,
    resource_type: str | None = None,
    resource_id: uuid.UUID | None = None,
    meta: RequestMeta | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    db.add(
        AuditLog(
            org_id=org_id,
            actor_user_id=actor_user_id,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            ip=meta.ip if meta else None,
            request_id=get_request_id(),
            metadata_=details or {},
        )
    )


async def list_entries(
    db: AsyncSession,
    *,
    org_id: uuid.UUID,
    limit: int,
    before_id: int | None,
    action: str | None,
    actor_user_id: uuid.UUID | None,
) -> list[AuditLog]:
    stmt = select(AuditLog).where(AuditLog.org_id == org_id)
    if before_id is not None:
        stmt = stmt.where(AuditLog.id < before_id)
    if action:
        stmt = stmt.where(AuditLog.action == action)
    if actor_user_id:
        stmt = stmt.where(AuditLog.actor_user_id == actor_user_id)
    return list((await db.execute(stmt.order_by(AuditLog.id.desc()).limit(limit))).scalars())
