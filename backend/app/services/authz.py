"""Role-based access control.

Permission model
----------------
Organisation roles:
    owner   everything an admin can do, plus managing owners/admins
    admin   manage users, create workspaces, manage any workspace's settings and
            members, read the audit log
    member  no organisation-level privileges

Workspace roles (via membership):
    viewer  READ   - see the workspace, its collections and (Phase 3+) documents
    editor  WRITE  - + create/rename collections, upload/edit documents
    admin   MANAGE - + members, workspace settings, delete collections, archive

Org owners/admins receive MANAGE on every workspace of their organisation but
**not** READ: managing a workspace does not grant access to its documents. An org
admin who needs content access must add themselves as a member, which is audited.

Resources the caller cannot see raise NotFoundError (404) rather than 403 so the
API does not reveal their existence.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ConflictError, NotFoundError, PermissionDeniedError
from app.db.models import OrgRole, Workspace, WorkspaceMembership, WorkspaceRole


class WorkspacePermission(StrEnum):
    READ = "read"
    WRITE = "write"
    MANAGE = "manage"


ROLE_PERMISSIONS: dict[WorkspaceRole, frozenset[WorkspacePermission]] = {
    WorkspaceRole.VIEWER: frozenset({WorkspacePermission.READ}),
    WorkspaceRole.EDITOR: frozenset({WorkspacePermission.READ, WorkspacePermission.WRITE}),
    WorkspaceRole.ADMIN: frozenset(WorkspacePermission),
}
ORG_ADMIN_ROLES = frozenset({OrgRole.OWNER, OrgRole.ADMIN})


@dataclass(frozen=True, slots=True)
class Principal:
    """The authenticated caller. Built from the database on every request."""

    user_id: uuid.UUID
    org_id: uuid.UUID
    org_role: OrgRole
    email: str

    @property
    def is_org_admin(self) -> bool:
        return self.org_role in ORG_ADMIN_ROLES


@dataclass(frozen=True, slots=True)
class WorkspaceAccess:
    workspace: Workspace
    role: WorkspaceRole | None  # None: org admin without membership
    permissions: frozenset[WorkspacePermission]


def effective_permissions(
    role: WorkspaceRole | None, *, is_org_admin: bool
) -> frozenset[WorkspacePermission]:
    perms: frozenset[WorkspacePermission] = ROLE_PERMISSIONS[role] if role else frozenset()
    if is_org_admin:
        perms = perms | {WorkspacePermission.MANAGE}
    return perms


def require_org_admin(principal: Principal) -> None:
    if not principal.is_org_admin:
        raise PermissionDeniedError("Organisation admin role required")


async def authorize_workspace(
    db: AsyncSession,
    principal: Principal,
    workspace_id: uuid.UUID,
    permission: WorkspacePermission | None,
    *,
    allow_archived: bool = False,
) -> WorkspaceAccess:
    """Resolve the caller's access to a workspace.

    ``permission=None`` only requires the workspace to be visible (member or org admin).
    """
    row = (
        await db.execute(
            select(Workspace, WorkspaceMembership.role)
            .outerjoin(
                WorkspaceMembership,
                (WorkspaceMembership.workspace_id == Workspace.id)
                & (WorkspaceMembership.user_id == principal.user_id),
            )
            .where(Workspace.id == workspace_id, Workspace.org_id == principal.org_id)
        )
    ).one_or_none()
    if row is None:
        raise NotFoundError("Workspace not found")
    workspace, role = row

    perms = effective_permissions(role, is_org_admin=principal.is_org_admin)
    if not perms:  # not a member and not an org admin: the workspace is invisible
        raise NotFoundError("Workspace not found")
    if permission is not None and permission not in perms:
        raise PermissionDeniedError(f"Workspace '{permission.value}' permission required")
    if workspace.archived_at is not None and not allow_archived:
        raise ConflictError("Workspace is archived")
    return WorkspaceAccess(workspace=workspace, role=role, permissions=perms)
