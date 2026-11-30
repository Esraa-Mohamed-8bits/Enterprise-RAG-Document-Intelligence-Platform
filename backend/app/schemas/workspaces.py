from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, StringConstraints

from app.db.models import WorkspaceRole
from app.services.authz import WorkspacePermission

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Description = Annotated[str, StringConstraints(max_length=2000)]


class WorkspaceCreate(BaseModel):
    name: Name
    description: Description | None = None


class WorkspaceUpdate(BaseModel):
    name: Name | None = None
    description: Description | None = None
    archived: bool | None = None


class WorkspaceOut(BaseModel):
    id: uuid.UUID
    name: str
    description: str | None
    created_at: datetime
    archived: bool
    my_role: WorkspaceRole | None
    permissions: list[WorkspacePermission]


class MemberAdd(BaseModel):
    user_id: uuid.UUID
    role: WorkspaceRole


class MemberUpdate(BaseModel):
    role: WorkspaceRole


class MemberOut(BaseModel):
    user_id: uuid.UUID
    email: str
    full_name: str
    role: WorkspaceRole
    added_at: datetime


class CollectionCreate(BaseModel):
    name: Name
    description: Description | None = None


class CollectionUpdate(BaseModel):
    name: Name | None = None
    description: Description | None = None


class CollectionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    workspace_id: uuid.UUID
    name: str
    description: str | None
    created_at: datetime
