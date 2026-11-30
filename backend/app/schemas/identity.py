"""Request/response models for auth, organisation and user endpoints."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, StringConstraints

from app.db.models import OrgRole, WorkspaceRole

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
# Upper bound only: the configurable policy (length, not based on email) is enforced server-side.
Password = Annotated[str, Field(min_length=1, max_length=128)]


class _Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class LoginRequest(BaseModel):
    email: EmailStr
    password: Password


class TokenResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"  # noqa: S105 - OAuth2 token type
    expires_in: int


class ChangePasswordRequest(BaseModel):
    current_password: Password
    new_password: Password


class OrgOut(_Out):
    id: uuid.UUID
    name: str
    slug: str
    created_at: datetime


class MeWorkspace(BaseModel):
    id: uuid.UUID
    name: str
    role: WorkspaceRole | None


class MeResponse(BaseModel):
    id: uuid.UUID
    email: str
    full_name: str
    org_role: OrgRole
    org: OrgOut
    workspaces: list[MeWorkspace]


class UserCreate(BaseModel):
    email: EmailStr
    full_name: Name
    password: Password
    org_role: OrgRole = OrgRole.MEMBER


class UserUpdate(BaseModel):
    full_name: Name | None = None
    org_role: OrgRole | None = None
    is_active: bool | None = None


class UserOut(_Out):
    id: uuid.UUID
    email: str
    full_name: str
    org_role: OrgRole
    is_active: bool
    last_login_at: datetime | None
    created_at: datetime


class UserPage(BaseModel):
    items: list[UserOut]
    next_cursor: str | None


class DirectoryEntry(_Out):
    id: uuid.UUID
    email: str
    full_name: str


class AuditEntryOut(BaseModel):
    id: int
    action: str
    actor_user_id: uuid.UUID | None
    resource_type: str | None
    resource_id: uuid.UUID | None
    ip: str | None
    request_id: str | None
    metadata: dict[str, Any]
    created_at: datetime


class AuditPage(BaseModel):
    items: list[AuditEntryOut]
    next_cursor: str | None
