from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Query, status

from app.api.deps import CurrentUser, DbDep, MetaDep, SettingsDep
from app.schemas.identity import (
    AuditEntryOut,
    AuditPage,
    DirectoryEntry,
    OrgOut,
    UserCreate,
    UserOut,
    UserPage,
    UserUpdate,
)
from app.services import audit
from app.services import users as user_service
from app.services.authz import require_org_admin
from app.services.pagination import MAX_PAGE_SIZE, decode_cursor, encode_cursor

router = APIRouter(prefix="/org", tags=["organisation"])

Limit = Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)]


@router.get("", response_model=OrgOut, summary="The caller's organisation")
async def get_org(principal: CurrentUser, db: DbDep) -> OrgOut:
    return OrgOut.model_validate(await user_service.get_org(db, principal))


@router.get("/users", response_model=UserPage, summary="List users (org admin)")
async def list_users(
    principal: CurrentUser,
    db: DbDep,
    limit: Limit = 50,
    cursor: str | None = None,
    include_inactive: bool = False,
    q: Annotated[str | None, Query(max_length=200)] = None,
) -> UserPage:
    page = await user_service.list_users(
        db, principal, limit=limit, cursor=cursor, include_inactive=include_inactive, query=q
    )
    return UserPage(
        items=[UserOut.model_validate(u) for u in page.items], next_cursor=page.next_cursor
    )


@router.post(
    "/users", response_model=UserOut, status_code=status.HTTP_201_CREATED, summary="Create a user"
)
async def create_user(
    body: UserCreate, principal: CurrentUser, db: DbDep, settings: SettingsDep, meta: MetaDep
) -> UserOut:
    user = await user_service.create_user(
        db,
        settings,
        principal,
        email=body.email,
        full_name=body.full_name,
        password=body.password,
        org_role=body.org_role,
        meta=meta,
    )
    return UserOut.model_validate(user)


@router.patch("/users/{user_id}", response_model=UserOut, summary="Update a user (org admin)")
async def update_user(
    user_id: uuid.UUID, body: UserUpdate, principal: CurrentUser, db: DbDep, meta: MetaDep
) -> UserOut:
    user = await user_service.update_user(
        db,
        principal,
        user_id,
        full_name=body.full_name,
        org_role=body.org_role,
        is_active=body.is_active,
        meta=meta,
    )
    return UserOut.model_validate(user)


@router.delete("/users/{user_id}", response_model=UserOut, summary="Deactivate a user (org admin)")
async def deactivate_user(
    user_id: uuid.UUID, principal: CurrentUser, db: DbDep, meta: MetaDep
) -> UserOut:
    # Users are deactivated, never hard-deleted, so audit history stays attributable.
    user = await user_service.update_user(
        db, principal, user_id, full_name=None, org_role=None, is_active=False, meta=meta
    )
    return UserOut.model_validate(user)


@router.get(
    "/directory", response_model=list[DirectoryEntry], summary="Find active users (any member)"
)
async def directory(
    principal: CurrentUser,
    db: DbDep,
    q: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
) -> list[DirectoryEntry]:
    users = await user_service.directory(db, principal, query=q, limit=limit)
    return [DirectoryEntry.model_validate(u) for u in users]


@router.get("/audit-log", response_model=AuditPage, summary="Audit log, newest first (org admin)")
async def audit_log(
    principal: CurrentUser,
    db: DbDep,
    limit: Limit = 50,
    cursor: str | None = None,
    action: Annotated[str | None, Query(max_length=100)] = None,
    actor_user_id: uuid.UUID | None = None,
) -> AuditPage:
    require_org_admin(principal)
    before_id = int(decode_cursor(cursor, 1)[0]) if cursor else None
    entries = await audit.list_entries(
        db,
        org_id=principal.org_id,
        limit=limit + 1,
        before_id=before_id,
        action=action,
        actor_user_id=actor_user_id,
    )
    has_more = len(entries) > limit
    entries = entries[:limit]
    return AuditPage(
        items=[
            AuditEntryOut(
                id=e.id,
                action=e.action,
                actor_user_id=e.actor_user_id,
                resource_type=e.resource_type,
                resource_id=e.resource_id,
                ip=str(e.ip) if e.ip is not None else None,
                request_id=e.request_id,
                metadata=e.metadata_,
                created_at=e.created_at,
            )
            for e in entries
        ],
        next_cursor=encode_cursor([entries[-1].id]) if has_more else None,
    )
