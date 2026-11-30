"""Organisation user management."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, replace

from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import ConflictError, InvalidInputError, NotFoundError, PermissionDeniedError
from app.core.security import hash_password, validate_password_policy
from app.db.models import Organization, OrgRole, User
from app.services import audit
from app.services.auth import revoke_all_sessions
from app.services.authz import ORG_ADMIN_ROLES, Principal, require_org_admin
from app.services.pagination import decode_cursor, encode_cursor


@dataclass(frozen=True, slots=True)
class Page[T]:
    items: list[T]
    next_cursor: str | None


def _check_password(settings: Settings, password: str, email: str) -> None:
    try:
        validate_password_policy(password, email=email, min_length=settings.password_min_length)
    except ValueError as exc:
        raise InvalidInputError(str(exc)) from exc


async def get_org(db: AsyncSession, principal: Principal) -> Organization:
    org = await db.get(Organization, principal.org_id)
    assert org is not None
    return org


async def _get_user_in_org(db: AsyncSession, principal: Principal, user_id: uuid.UUID) -> User:
    user = await db.get(User, user_id, with_for_update=True)
    if user is None or user.org_id != principal.org_id:
        raise NotFoundError("User not found")
    return user


def _require_owner_for(principal: Principal, *roles: OrgRole | None) -> None:
    """Only owners may grant, revoke or modify owner/admin roles."""
    if any(r in ORG_ADMIN_ROLES for r in roles) and principal.org_role is not OrgRole.OWNER:
        raise PermissionDeniedError("Only an organisation owner can manage admin or owner accounts")


async def create_user(
    db: AsyncSession,
    settings: Settings,
    principal: Principal,
    *,
    email: str,
    full_name: str,
    password: str,
    org_role: OrgRole,
    meta: audit.RequestMeta,
) -> User:
    require_org_admin(principal)
    _require_owner_for(principal, org_role)
    _check_password(settings, password, email)
    user = User(
        org_id=principal.org_id,
        email=email.strip(),
        full_name=full_name.strip(),
        password_hash=await hash_password(password),
        org_role=org_role,
    )
    db.add(user)
    try:
        await db.flush()
    except IntegrityError as exc:
        raise ConflictError("A user with this email already exists") from exc
    audit.record(
        db,
        org_id=principal.org_id,
        action="user.create",
        actor_user_id=principal.user_id,
        resource_type="user",
        resource_id=user.id,
        meta=meta,
        details={"org_role": org_role.value},
    )
    await db.commit()
    return user


async def list_users(
    db: AsyncSession,
    principal: Principal,
    *,
    limit: int,
    cursor: str | None,
    include_inactive: bool,
    query: str | None,
) -> Page[User]:
    require_org_admin(principal)
    stmt = select(User).where(User.org_id == principal.org_id)
    if not include_inactive:
        stmt = stmt.where(User.is_active.is_(True))
    if query:
        stmt = stmt.where(_search(query))
    if cursor:
        email, user_id = decode_cursor(cursor, 2)
        stmt = stmt.where(
            or_(User.email > email, (User.email == email) & (User.id > uuid.UUID(str(user_id))))
        )
    rows = list((await db.execute(stmt.order_by(User.email, User.id).limit(limit + 1))).scalars())
    next_cursor = (
        encode_cursor([rows[limit - 1].email, rows[limit - 1].id]) if len(rows) > limit else None
    )
    return Page(rows[:limit], next_cursor)


def _search(query: str) -> ColumnElement[bool]:
    pattern = "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    return or_(User.email.ilike(pattern), User.full_name.ilike(pattern))


async def directory(
    db: AsyncSession, principal: Principal, *, query: str | None, limit: int
) -> list[User]:
    """Minimal user lookup (id, name, email) for any org member, e.g. to add workspace members."""
    stmt = select(User).where(User.org_id == principal.org_id, User.is_active.is_(True))
    if query:
        stmt = stmt.where(_search(query))
    return list((await db.execute(stmt.order_by(User.full_name, User.id).limit(limit))).scalars())


async def _active_owner_count(db: AsyncSession, org_id: uuid.UUID) -> int:
    return int(
        (
            await db.execute(
                select(func.count())
                .select_from(User)
                .where(
                    User.org_id == org_id, User.org_role == OrgRole.OWNER, User.is_active.is_(True)
                )
            )
        ).scalar_one()
    )


async def update_user(
    db: AsyncSession,
    principal: Principal,
    user_id: uuid.UUID,
    *,
    full_name: str | None,
    org_role: OrgRole | None,
    is_active: bool | None,
    meta: audit.RequestMeta,
) -> User:
    require_org_admin(principal)
    if org_role is not None or is_active is not None:
        # Serialise role/activation changes per organisation (lock order: org, then
        # users) so two owners demoting each other concurrently cannot leave zero owners.
        await db.execute(
            select(Organization.id).where(Organization.id == principal.org_id).with_for_update()
        )
        # Re-read the caller's role after acquiring the lock: a concurrent request may
        # just have demoted or deactivated them.
        actor = await db.get(User, principal.user_id, populate_existing=True)
        if actor is None or not actor.is_active:
            raise PermissionDeniedError("Organisation admin role required")
        principal = replace(principal, org_role=actor.org_role)
        require_org_admin(principal)
    user = await _get_user_in_org(db, principal, user_id)
    changes: dict[str, object] = {}

    if user.id == principal.user_id and (org_role is not None or is_active is False):
        raise PermissionDeniedError("You cannot change your own role or deactivate yourself")

    if org_role is not None and org_role is not user.org_role:
        _require_owner_for(principal, org_role, user.org_role)
        if user.org_role is OrgRole.OWNER and await _active_owner_count(db, user.org_id) <= 1:
            raise ConflictError("An organisation must keep at least one active owner")
        changes["org_role"] = [user.org_role.value, org_role.value]
        user.org_role = org_role

    if is_active is not None and is_active != user.is_active:
        _require_owner_for(principal, user.org_role)
        if (
            not is_active
            and user.org_role is OrgRole.OWNER
            and await _active_owner_count(db, user.org_id) <= 1
        ):
            raise ConflictError("An organisation must keep at least one active owner")
        changes["is_active"] = [user.is_active, is_active]
        user.is_active = is_active
        if not is_active:
            await revoke_all_sessions(db, user.id)

    if full_name is not None and full_name.strip() != user.full_name:
        changes["full_name"] = True
        user.full_name = full_name.strip()

    if changes:
        action = "user.deactivate" if changes.get("is_active") == [True, False] else "user.update"
        audit.record(
            db,
            org_id=principal.org_id,
            action=action,
            actor_user_id=principal.user_id,
            resource_type="user",
            resource_id=user.id,
            meta=meta,
            details={"changes": changes},
        )
        await db.commit()
    return user
