"""Password hashing, access tokens (JWT) and opaque refresh tokens."""

from __future__ import annotations

import hashlib
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import jwt
from anyio import to_thread
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from app.core.config import Settings

_hasher = PasswordHasher()  # argon2id with library-recommended parameters (RFC 9106)

# Verified when the email does not exist so that response time does not reveal
# whether an account exists.
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(16))

JWT_ALGORITHM = "HS256"
ACCESS_TOKEN_TYPE = "access"  # noqa: S105 - JWT "typ" claim, not a secret


async def hash_password(password: str) -> str:
    # argon2 is deliberately CPU/memory heavy: keep it off the event loop.
    return await to_thread.run_sync(_hasher.hash, password)


async def verify_password(password: str, password_hash: str | None) -> bool:
    def _verify() -> bool:
        try:
            return _hasher.verify(password_hash or _DUMMY_HASH, password) and bool(password_hash)
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            return False

    return await to_thread.run_sync(_verify)


def password_needs_rehash(password_hash: str) -> bool:
    return _hasher.check_needs_rehash(password_hash)


def validate_password_policy(password: str, *, email: str, min_length: int) -> None:
    """Length-based policy (NIST SP 800-63B): no composition rules, but no trivial reuse."""
    if len(password) < min_length:
        raise ValueError(f"Password must be at least {min_length} characters")
    if len(password) > 128:
        raise ValueError("Password must be at most 128 characters")
    if password.strip().lower() in {email.lower(), email.split("@")[0].lower()}:
        raise ValueError("Password must not be based on the email address")


# --- Access tokens -------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AccessTokenClaims:
    user_id: uuid.UUID
    org_id: uuid.UUID
    jti: str
    password_version: int
    expires_at: datetime


class InvalidTokenError(Exception):
    pass


def create_access_token(
    settings: Settings,
    *,
    user_id: uuid.UUID,
    org_id: uuid.UUID,
    password_version: int,
    now: datetime | None = None,
) -> tuple[str, int]:
    """``password_version`` binds the token to the user's current password: changing
    the password changes the version and invalidates all outstanding access tokens."""
    issued = now or datetime.now(UTC)
    ttl = settings.jwt_access_ttl_seconds
    payload = {
        "sub": str(user_id),
        "org": str(org_id),
        "typ": ACCESS_TOKEN_TYPE,
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
        "iat": issued,
        "nbf": issued,
        "exp": issued + timedelta(seconds=ttl),
        "jti": uuid.uuid4().hex,
        "pwv": password_version,
    }
    token = jwt.encode(payload, settings.jwt_secret.get_secret_value(), algorithm=JWT_ALGORITHM)
    return token, ttl


def decode_access_token(settings: Settings, token: str) -> AccessTokenClaims:
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret.get_secret_value(),
            algorithms=[JWT_ALGORITHM],  # pinned: rejects "none" and algorithm confusion
            audience=settings.jwt_audience,
            issuer=settings.jwt_issuer,
            options={"require": ["exp", "iat", "sub", "org", "jti", "typ", "pwv"]},
        )
        if payload["typ"] != ACCESS_TOKEN_TYPE:
            raise InvalidTokenError("wrong token type")
        return AccessTokenClaims(
            user_id=uuid.UUID(payload["sub"]),
            org_id=uuid.UUID(payload["org"]),
            jti=payload["jti"],
            password_version=int(payload["pwv"]),
            expires_at=datetime.fromtimestamp(payload["exp"], tz=UTC),
        )
    except (jwt.PyJWTError, ValueError, KeyError) as exc:
        raise InvalidTokenError(type(exc).__name__) from exc


# --- Refresh tokens --------------------------------------------------------------


def new_refresh_token() -> str:
    """Opaque, high-entropy token; only its SHA-256 digest is stored."""
    return secrets.token_urlsafe(32)


def hash_refresh_token(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()
