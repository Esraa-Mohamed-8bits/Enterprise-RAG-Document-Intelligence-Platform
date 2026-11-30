"""Authentication: login, refresh-token rotation, logout, password change.

Refresh tokens form *families*: every login starts a family and every refresh
revokes the presented token and issues a successor in the same family. Presenting
an already-revoked token means it was copied (stolen or replayed), so the whole
family is revoked and the user must log in again.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import AuthenticationError, InvalidInputError
from app.core.logging import get_logger
from app.core.security import (
    InvalidTokenError,
    create_access_token,
    decode_access_token,
    hash_password,
    hash_refresh_token,
    new_refresh_token,
    password_needs_rehash,
    validate_password_policy,
    verify_password,
)
from app.db.models import RefreshToken, User
from app.services import audit
from app.services.authz import Principal

logger = get_logger(__name__)

INVALID_CREDENTIALS = "Invalid email or password, or the account is temporarily locked"


@dataclass(frozen=True, slots=True)
class IssuedTokens:
    access_token: str
    expires_in: int
    refresh_token: str
    refresh_expires_at: datetime


def _now() -> datetime:
    return datetime.now(UTC)


def password_version(user: User) -> int:
    changed = user.password_changed_at
    return 0 if changed is None else int(changed.timestamp() * 1_000_000)


async def _issue(
    db: AsyncSession,
    settings: Settings,
    user: User,
    *,
    family_id: uuid.UUID,
    meta: audit.RequestMeta,
) -> IssuedTokens:
    access, ttl = create_access_token(
        settings, user_id=user.id, org_id=user.org_id, password_version=password_version(user)
    )
    refresh = new_refresh_token()
    expires_at = _now() + timedelta(seconds=settings.jwt_refresh_ttl_seconds)
    db.add(
        RefreshToken(
            user_id=user.id,
            family_id=family_id,
            token_hash=hash_refresh_token(refresh),
            expires_at=expires_at,
            user_agent=(meta.user_agent or "")[:512] or None,
            ip=meta.ip,
        )
    )
    return IssuedTokens(access, ttl, refresh, expires_at)


async def login(
    db: AsyncSession, settings: Settings, *, email: str, password: str, meta: audit.RequestMeta
) -> IssuedTokens:
    user = (
        await db.execute(select(User).where(User.email == email.strip()).with_for_update())
    ).scalar_one_or_none()

    # Always run the hash verification so timing does not reveal whether the email exists.
    password_ok = await verify_password(password, user.password_hash if user else None)

    if user is None:
        raise AuthenticationError(INVALID_CREDENTIALS)

    now = _now()
    locked = user.locked_until is not None and user.locked_until > now
    if locked or not user.is_active or not password_ok:
        reason = "locked" if locked else "inactive" if not user.is_active else "password"
        if not locked and user.is_active:
            user.failed_logins += 1
            if user.failed_logins >= settings.max_failed_logins:
                user.locked_until = now + timedelta(seconds=settings.lockout_seconds)
                user.failed_logins = 0
                audit.record(
                    db,
                    org_id=user.org_id,
                    action="auth.locked",
                    actor_user_id=user.id,
                    resource_type="user",
                    resource_id=user.id,
                    meta=meta,
                )
        audit.record(
            db,
            org_id=user.org_id,
            action="auth.login_failed",
            actor_user_id=user.id,
            resource_type="user",
            resource_id=user.id,
            meta=meta,
            details={"reason": reason},
        )
        await db.commit()
        raise AuthenticationError(INVALID_CREDENTIALS)

    assert user.password_hash is not None  # password_ok implies a hash exists
    if password_needs_rehash(user.password_hash):
        user.password_hash = await hash_password(password)
    user.failed_logins = 0
    user.locked_until = None
    user.last_login_at = now
    tokens = await _issue(db, settings, user, family_id=uuid.uuid4(), meta=meta)
    audit.record(
        db,
        org_id=user.org_id,
        action="auth.login",
        actor_user_id=user.id,
        resource_type="user",
        resource_id=user.id,
        meta=meta,
    )
    await db.commit()
    return tokens


async def _revoke_family(db: AsyncSession, family_id: uuid.UUID) -> None:
    await db.execute(
        update(RefreshToken)
        .where(RefreshToken.family_id == family_id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=_now())
    )


async def refresh(
    db: AsyncSession, settings: Settings, *, refresh_token: str | None, meta: audit.RequestMeta
) -> IssuedTokens:
    if not refresh_token:
        raise AuthenticationError("Missing refresh token")
    stored = (
        await db.execute(
            select(RefreshToken)
            .where(RefreshToken.token_hash == hash_refresh_token(refresh_token))
            .with_for_update()
        )
    ).scalar_one_or_none()
    if stored is None:
        raise AuthenticationError("Invalid refresh token")

    user = await db.get(User, stored.user_id)
    assert user is not None  # FK with ON DELETE CASCADE

    if stored.revoked_at is not None:
        await _revoke_family(db, stored.family_id)
        audit.record(
            db,
            org_id=user.org_id,
            action="auth.refresh_reuse_detected",
            actor_user_id=user.id,
            resource_type="user",
            resource_id=user.id,
            meta=meta,
            details={"family_id": str(stored.family_id)},
        )
        await db.commit()
        logger.warning("refresh_token_reuse", user_id=str(user.id))
        raise AuthenticationError("Invalid refresh token")

    if stored.expires_at <= _now() or not user.is_active:
        raise AuthenticationError("Invalid refresh token")

    stored.revoked_at = _now()
    tokens = await _issue(db, settings, user, family_id=stored.family_id, meta=meta)
    await db.commit()
    return tokens


async def logout(db: AsyncSession, *, refresh_token: str | None, meta: audit.RequestMeta) -> None:
    if not refresh_token:
        return
    stored = (
        await db.execute(
            select(RefreshToken).where(RefreshToken.token_hash == hash_refresh_token(refresh_token))
        )
    ).scalar_one_or_none()
    if stored is None:
        return
    await _revoke_family(db, stored.family_id)
    user = await db.get(User, stored.user_id)
    if user is not None:
        audit.record(
            db,
            org_id=user.org_id,
            action="auth.logout",
            actor_user_id=user.id,
            resource_type="user",
            resource_id=user.id,
            meta=meta,
        )
    await db.commit()


async def revoke_all_sessions(db: AsyncSession, user_id: uuid.UUID) -> None:
    await db.execute(
        update(RefreshToken)
        .where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=_now())
    )


async def change_password(
    db: AsyncSession,
    settings: Settings,
    principal: Principal,
    *,
    current_password: str,
    new_password: str,
    meta: audit.RequestMeta,
) -> None:
    user = await db.get(User, principal.user_id, with_for_update=True)
    assert user is not None
    if not await verify_password(current_password, user.password_hash):
        raise AuthenticationError("Current password is incorrect")
    try:
        validate_password_policy(
            new_password, email=user.email, min_length=settings.password_min_length
        )
    except ValueError as exc:
        raise InvalidInputError(str(exc)) from exc
    if await verify_password(new_password, user.password_hash):
        raise InvalidInputError("New password must differ from the current password")
    user.password_hash = await hash_password(new_password)
    user.password_changed_at = _now()
    await revoke_all_sessions(db, user.id)  # sign out other devices
    audit.record(
        db,
        org_id=user.org_id,
        action="auth.password_changed",
        actor_user_id=user.id,
        resource_type="user",
        resource_id=user.id,
        meta=meta,
    )
    await db.commit()


async def authenticate_access_token(db: AsyncSession, settings: Settings, token: str) -> Principal:
    try:
        claims = decode_access_token(settings, token)
    except InvalidTokenError as exc:
        raise AuthenticationError("Invalid or expired access token") from exc

    user = await db.get(User, claims.user_id)
    # The user is re-read on every request so deactivation and role changes apply
    # immediately, not when the access token expires.
    if user is None or not user.is_active or user.org_id != claims.org_id:
        raise AuthenticationError("Invalid or expired access token")
    # Tokens issued before a password change carry an outdated version.
    if claims.password_version != password_version(user):
        raise AuthenticationError("Invalid or expired access token")
    return Principal(user_id=user.id, org_id=user.org_id, org_role=user.org_role, email=user.email)
