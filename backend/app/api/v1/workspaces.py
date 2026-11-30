from __future__ import annotations

import uuid

from fastapi import APIRouter, Response, status

from app.api.deps import CurrentUser, DbDep, MetaDep
from app.schemas.workspaces import (
    CollectionCreate,
    CollectionOut,
    CollectionUpdate,
    MemberAdd,
    MemberOut,
    MemberUpdate,
    WorkspaceCreate,
    WorkspaceOut,
    WorkspaceUpdate,
)
from app.services import workspaces as ws_service

router = APIRouter(prefix="/workspaces", tags=["workspaces"])


def _ws_out(view: ws_service.WorkspaceView) -> WorkspaceOut:
    ws = view.workspace
    return WorkspaceOut(
        id=ws.id,
        name=ws.name,
        description=ws.description,
        created_at=ws.created_at,
        archived=ws.archived_at is not None,
        my_role=view.role,
        permissions=sorted(view.permissions),
    )


def _member_out(view: ws_service.MemberView) -> MemberOut:
    return MemberOut(
        user_id=view.user.id,
        email=view.user.email,
        full_name=view.user.full_name,
        role=view.membership.role,
        added_at=view.membership.created_at,
    )


# --- Workspaces --------------------------------------------------------------------


@router.get("", response_model=list[WorkspaceOut], summary="Workspaces visible to the caller")
async def list_workspaces(
    principal: CurrentUser, db: DbDep, include_archived: bool = False
) -> list[WorkspaceOut]:
    views = await ws_service.list_workspaces(db, principal, include_archived=include_archived)
    return [_ws_out(v) for v in views]


@router.post(
    "",
    response_model=WorkspaceOut,
    status_code=status.HTTP_201_CREATED,
    summary="Create (org admin)",
)
async def create_workspace(
    body: WorkspaceCreate, principal: CurrentUser, db: DbDep, meta: MetaDep
) -> WorkspaceOut:
    view = await ws_service.create_workspace(
        db, principal, name=body.name, description=body.description, meta=meta
    )
    return _ws_out(view)


@router.get("/{workspace_id}", response_model=WorkspaceOut)
async def get_workspace(workspace_id: uuid.UUID, principal: CurrentUser, db: DbDep) -> WorkspaceOut:
    return _ws_out(await ws_service.get_workspace(db, principal, workspace_id))


@router.patch(
    "/{workspace_id}", response_model=WorkspaceOut, summary="Rename / describe / (un)archive"
)
async def update_workspace(
    workspace_id: uuid.UUID, body: WorkspaceUpdate, principal: CurrentUser, db: DbDep, meta: MetaDep
) -> WorkspaceOut:
    view = await ws_service.update_workspace(
        db,
        principal,
        workspace_id,
        name=body.name,
        description=body.description,
        archived=body.archived,
        meta=meta,
    )
    return _ws_out(view)


@router.delete("/{workspace_id}", response_model=WorkspaceOut, summary="Archive a workspace")
async def archive_workspace(
    workspace_id: uuid.UUID, principal: CurrentUser, db: DbDep, meta: MetaDep
) -> WorkspaceOut:
    view = await ws_service.update_workspace(
        db, principal, workspace_id, name=None, description=None, archived=True, meta=meta
    )
    return _ws_out(view)


# --- Members ------------------------------------------------------------------------


@router.get("/{workspace_id}/members", response_model=list[MemberOut])
async def list_members(
    workspace_id: uuid.UUID, principal: CurrentUser, db: DbDep
) -> list[MemberOut]:
    return [_member_out(v) for v in await ws_service.list_members(db, principal, workspace_id)]


@router.post(
    "/{workspace_id}/members", response_model=MemberOut, status_code=status.HTTP_201_CREATED
)
async def add_member(
    workspace_id: uuid.UUID, body: MemberAdd, principal: CurrentUser, db: DbDep, meta: MetaDep
) -> MemberOut:
    view = await ws_service.add_member(
        db, principal, workspace_id, user_id=body.user_id, role=body.role, meta=meta
    )
    return _member_out(view)


@router.patch("/{workspace_id}/members/{user_id}", response_model=MemberOut)
async def update_member(
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    body: MemberUpdate,
    principal: CurrentUser,
    db: DbDep,
    meta: MetaDep,
) -> MemberOut:
    view = await ws_service.update_member(
        db, principal, workspace_id, user_id, role=body.role, meta=meta
    )
    return _member_out(view)


@router.delete("/{workspace_id}/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_member(
    workspace_id: uuid.UUID, user_id: uuid.UUID, principal: CurrentUser, db: DbDep, meta: MetaDep
) -> Response:
    await ws_service.remove_member(db, principal, workspace_id, user_id, meta=meta)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- Collections ----------------------------------------------------------------------


@router.get("/{workspace_id}/collections", response_model=list[CollectionOut])
async def list_collections(
    workspace_id: uuid.UUID, principal: CurrentUser, db: DbDep
) -> list[CollectionOut]:
    rows = await ws_service.list_collections(db, principal, workspace_id)
    return [CollectionOut.model_validate(c) for c in rows]


@router.post(
    "/{workspace_id}/collections", response_model=CollectionOut, status_code=status.HTTP_201_CREATED
)
async def create_collection(
    workspace_id: uuid.UUID,
    body: CollectionCreate,
    principal: CurrentUser,
    db: DbDep,
    meta: MetaDep,
) -> CollectionOut:
    collection = await ws_service.create_collection(
        db, principal, workspace_id, name=body.name, description=body.description, meta=meta
    )
    return CollectionOut.model_validate(collection)


@router.patch("/{workspace_id}/collections/{collection_id}", response_model=CollectionOut)
async def update_collection(
    workspace_id: uuid.UUID,
    collection_id: uuid.UUID,
    body: CollectionUpdate,
    principal: CurrentUser,
    db: DbDep,
    meta: MetaDep,
) -> CollectionOut:
    collection = await ws_service.update_collection(
        db,
        principal,
        workspace_id,
        collection_id,
        name=body.name,
        description=body.description,
        meta=meta,
    )
    return CollectionOut.model_validate(collection)


@router.delete(
    "/{workspace_id}/collections/{collection_id}", status_code=status.HTTP_204_NO_CONTENT
)
async def delete_collection(
    workspace_id: uuid.UUID,
    collection_id: uuid.UUID,
    principal: CurrentUser,
    db: DbDep,
    meta: MetaDep,
) -> Response:
    await ws_service.delete_collection(db, principal, workspace_id, collection_id, meta=meta)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
