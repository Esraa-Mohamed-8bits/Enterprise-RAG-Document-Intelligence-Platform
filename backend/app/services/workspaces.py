"""Workspaces, memberships and collections."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ConflictError, NotFoundError
from app.db.models import Collection, User, Workspace, WorkspaceMembership, WorkspaceRole
from app.services import audit
from app.services.authz import (
    Principal,
    WorkspaceAccess,
    WorkspacePermission,
    authorize_workspace,
    effective_permissions,
    require_org_admin,
)


@dataclass(frozen=True, slots=True)
class WorkspaceView:
    workspace: Workspace
    role: WorkspaceRole | None
    permissions: frozenset[WorkspacePermission]


@dataclass(frozen=True, slots=True)
class MemberView:
    user: User
    membership: WorkspaceMembership


def _view(access: WorkspaceAccess) -> WorkspaceView:
    return WorkspaceView(access.workspace, access.role, access.permissions)


async def _flush_or_conflict(db: AsyncSession, message: str) -> None:
    try:
        await db.flush()
    except IntegrityError as exc:
        raise ConflictError(message) from exc


# --- Workspaces --------------------------------------------------------------------


async def list_workspaces(
    db: AsyncSession, principal: Principal, *, include_archived: bool
) -> list[WorkspaceView]:
    stmt = (
        select(Workspace, WorkspaceMembership.role)
        .outerjoin(
            WorkspaceMembership,
            (WorkspaceMembership.workspace_id == Workspace.id)
            & (WorkspaceMembership.user_id == principal.user_id),
        )
        .where(Workspace.org_id == principal.org_id)
    )
    if not principal.is_org_admin:
        stmt = stmt.where(WorkspaceMembership.user_id.is_not(None))
    if not include_archived:
        stmt = stmt.where(Workspace.archived_at.is_(None))
    rows = (await db.execute(stmt.order_by(Workspace.name, Workspace.id))).all()
    return [
        WorkspaceView(ws, role, effective_permissions(role, is_org_admin=principal.is_org_admin))
        for ws, role in rows
    ]


async def create_workspace(
    db: AsyncSession,
    principal: Principal,
    *,
    name: str,
    description: str | None,
    meta: audit.RequestMeta,
) -> WorkspaceView:
    require_org_admin(principal)
    ws = Workspace(
        org_id=principal.org_id,
        name=name.strip(),
        description=description,
        created_by=principal.user_id,
    )
    db.add(ws)
    await _flush_or_conflict(db, "A workspace with this name already exists")
    db.add(
        WorkspaceMembership(
            workspace_id=ws.id,
            user_id=principal.user_id,
            org_id=principal.org_id,
            role=WorkspaceRole.ADMIN,
        )
    )
    audit.record(
        db,
        org_id=principal.org_id,
        action="workspace.create",
        actor_user_id=principal.user_id,
        resource_type="workspace",
        resource_id=ws.id,
        meta=meta,
    )
    await db.commit()
    return WorkspaceView(
        ws, WorkspaceRole.ADMIN, effective_permissions(WorkspaceRole.ADMIN, is_org_admin=True)
    )


async def get_workspace(
    db: AsyncSession, principal: Principal, workspace_id: uuid.UUID
) -> WorkspaceView:
    return _view(await authorize_workspace(db, principal, workspace_id, None, allow_archived=True))


async def update_workspace(
    db: AsyncSession,
    principal: Principal,
    workspace_id: uuid.UUID,
    *,
    name: str | None,
    description: str | None,
    archived: bool | None,
    meta: audit.RequestMeta,
) -> WorkspaceView:
    access = await authorize_workspace(
        db, principal, workspace_id, WorkspacePermission.MANAGE, allow_archived=True
    )
    ws = access.workspace
    if ws.archived_at is not None and archived is not False:
        raise ConflictError("Workspace is archived; unarchive it first")
    changes: list[str] = []
    if name is not None and name.strip() != ws.name:
        ws.name = name.strip()
        changes.append("name")
    if description is not None and description != ws.description:
        ws.description = description
        changes.append("description")
    if archived is not None and archived != (ws.archived_at is not None):
        ws.archived_at = datetime.now(UTC) if archived else None
        changes.append("archived" if archived else "unarchived")
    if changes:
        await _flush_or_conflict(db, "A workspace with this name already exists")
        action = (
            "workspace.archive"
            if "archived" in changes
            else "workspace.unarchive"
            if "unarchived" in changes
            else "workspace.update"
        )
        audit.record(
            db,
            org_id=principal.org_id,
            action=action,
            actor_user_id=principal.user_id,
            resource_type="workspace",
            resource_id=ws.id,
            meta=meta,
            details={"fields": changes},
        )
        await db.commit()
    return _view(access)


# --- Memberships ---------------------------------------------------------------------


async def list_members(
    db: AsyncSession, principal: Principal, workspace_id: uuid.UUID
) -> list[MemberView]:
    await authorize_workspace(db, principal, workspace_id, None, allow_archived=True)
    rows = (
        await db.execute(
            select(User, WorkspaceMembership)
            .join(WorkspaceMembership, WorkspaceMembership.user_id == User.id)
            .where(WorkspaceMembership.workspace_id == workspace_id)
            .order_by(User.full_name, User.id)
        )
    ).all()
    return [MemberView(user, membership) for user, membership in rows]


async def _admin_count(db: AsyncSession, workspace_id: uuid.UUID) -> int:
    return int(
        (
            await db.execute(
                select(func.count())
                .select_from(WorkspaceMembership)
                .where(
                    WorkspaceMembership.workspace_id == workspace_id,
                    WorkspaceMembership.role == WorkspaceRole.ADMIN,
                )
            )
        ).scalar_one()
    )


async def _get_membership(
    db: AsyncSession, workspace_id: uuid.UUID, user_id: uuid.UUID
) -> tuple[User, WorkspaceMembership]:
    row = (
        await db.execute(
            select(User, WorkspaceMembership)
            .join(WorkspaceMembership, WorkspaceMembership.user_id == User.id)
            .where(
                WorkspaceMembership.workspace_id == workspace_id,
                WorkspaceMembership.user_id == user_id,
            )
            .with_for_update(of=WorkspaceMembership)
        )
    ).one_or_none()
    if row is None:
        raise NotFoundError("Member not found")
    return row[0], row[1]


async def add_member(
    db: AsyncSession,
    principal: Principal,
    workspace_id: uuid.UUID,
    *,
    user_id: uuid.UUID,
    role: WorkspaceRole,
    meta: audit.RequestMeta,
) -> MemberView:
    await authorize_workspace(db, principal, workspace_id, WorkspacePermission.MANAGE)
    user = await db.get(User, user_id)
    if user is None or user.org_id != principal.org_id or not user.is_active:
        raise NotFoundError("User not found")
    membership = WorkspaceMembership(
        workspace_id=workspace_id, user_id=user_id, org_id=principal.org_id, role=role
    )
    db.add(membership)
    await _flush_or_conflict(db, "User is already a member of this workspace")
    audit.record(
        db,
        org_id=principal.org_id,
        action="membership.add",
        actor_user_id=principal.user_id,
        resource_type="workspace",
        resource_id=workspace_id,
        meta=meta,
        details={"user_id": str(user_id), "role": role.value},
    )
    await db.commit()
    return MemberView(user, membership)


async def update_member(
    db: AsyncSession,
    principal: Principal,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    *,
    role: WorkspaceRole,
    meta: audit.RequestMeta,
) -> MemberView:
    await authorize_workspace(db, principal, workspace_id, WorkspacePermission.MANAGE)
    user, membership = await _get_membership(db, workspace_id, user_id)
    demoting_admin = membership.role is WorkspaceRole.ADMIN and role is not WorkspaceRole.ADMIN
    if demoting_admin and await _admin_count(db, workspace_id) <= 1:
        raise ConflictError("A workspace must keep at least one admin")
    if membership.role is not role:
        audit.record(
            db,
            org_id=principal.org_id,
            action="membership.update",
            actor_user_id=principal.user_id,
            resource_type="workspace",
            resource_id=workspace_id,
            meta=meta,
            details={"user_id": str(user_id), "role": [membership.role.value, role.value]},
        )
        membership.role = role
        await db.commit()
    return MemberView(user, membership)


async def remove_member(
    db: AsyncSession,
    principal: Principal,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    *,
    meta: audit.RequestMeta,
) -> None:
    await authorize_workspace(db, principal, workspace_id, WorkspacePermission.MANAGE)
    _, membership = await _get_membership(db, workspace_id, user_id)
    if membership.role is WorkspaceRole.ADMIN and await _admin_count(db, workspace_id) <= 1:
        raise ConflictError("A workspace must keep at least one admin")
    await db.delete(membership)
    audit.record(
        db,
        org_id=principal.org_id,
        action="membership.remove",
        actor_user_id=principal.user_id,
        resource_type="workspace",
        resource_id=workspace_id,
        meta=meta,
        details={"user_id": str(user_id)},
    )
    await db.commit()


# --- Collections -----------------------------------------------------------------------


async def list_collections(
    db: AsyncSession, principal: Principal, workspace_id: uuid.UUID
) -> list[Collection]:
    await authorize_workspace(
        db, principal, workspace_id, WorkspacePermission.READ, allow_archived=True
    )
    stmt = select(Collection).where(Collection.workspace_id == workspace_id)
    return list((await db.execute(stmt.order_by(Collection.name, Collection.id))).scalars())


async def create_collection(
    db: AsyncSession,
    principal: Principal,
    workspace_id: uuid.UUID,
    *,
    name: str,
    description: str | None,
    meta: audit.RequestMeta,
) -> Collection:
    await authorize_workspace(db, principal, workspace_id, WorkspacePermission.WRITE)
    collection = Collection(
        org_id=principal.org_id,
        workspace_id=workspace_id,
        name=name.strip(),
        description=description,
        created_by=principal.user_id,
    )
    db.add(collection)
    await _flush_or_conflict(db, "A collection with this name already exists in the workspace")
    audit.record(
        db,
        org_id=principal.org_id,
        action="collection.create",
        actor_user_id=principal.user_id,
        resource_type="collection",
        resource_id=collection.id,
        meta=meta,
    )
    await db.commit()
    return collection


async def _get_collection(
    db: AsyncSession, workspace_id: uuid.UUID, collection_id: uuid.UUID
) -> Collection:
    collection = await db.get(Collection, collection_id, with_for_update=True)
    if collection is None or collection.workspace_id != workspace_id:
        raise NotFoundError("Collection not found")
    return collection


async def update_collection(
    db: AsyncSession,
    principal: Principal,
    workspace_id: uuid.UUID,
    collection_id: uuid.UUID,
    *,
    name: str | None,
    description: str | None,
    meta: audit.RequestMeta,
) -> Collection:
    await authorize_workspace(db, principal, workspace_id, WorkspacePermission.WRITE)
    collection = await _get_collection(db, workspace_id, collection_id)
    if name is not None:
        collection.name = name.strip()
    if description is not None:
        collection.description = description
    await _flush_or_conflict(db, "A collection with this name already exists in the workspace")
    audit.record(
        db,
        org_id=principal.org_id,
        action="collection.update",
        actor_user_id=principal.user_id,
        resource_type="collection",
        resource_id=collection.id,
        meta=meta,
    )
    await db.commit()
    return collection


async def delete_collection(
    db: AsyncSession,
    principal: Principal,
    workspace_id: uuid.UUID,
    collection_id: uuid.UUID,
    *,
    meta: audit.RequestMeta,
) -> None:
    await authorize_workspace(db, principal, workspace_id, WorkspacePermission.MANAGE)
    collection = await _get_collection(db, workspace_id, collection_id)
    await db.delete(collection)
    audit.record(
        db,
        org_id=principal.org_id,
        action="collection.delete",
        actor_user_id=principal.user_id,
        resource_type="collection",
        resource_id=collection_id,
        meta=meta,
        details={"name": collection.name},
    )
    await db.commit()
