"""Shared FastAPI dependencies: settings, DB session, authentication, rate limiting."""

from __future__ import annotations

import ipaddress
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import AuthenticationError, RateLimitedError
from app.services import audit
from app.services.auth import authenticate_access_token
from app.services.authz import Principal
from app.services.rate_limit import RateLimiter, RateLimitResult

_bearer = HTTPBearer(auto_error=False)


def get_settings_dep(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


async def get_db(request: Request) -> AsyncIterator[AsyncSession]:
    """One session per request. Services commit explicitly; anything left uncommitted
    (e.g. after an error) is rolled back when the session closes."""
    async with request.app.state.session_factory() as session:
        yield session


def get_rate_limiter(request: Request) -> RateLimiter:
    limiter: RateLimiter = request.app.state.rate_limiter
    return limiter


def _client_ip(request: Request) -> str | None:
    """The client address if it is a valid IP (unix sockets / test clients are not)."""
    host = request.client.host if request.client else None
    if host is None:
        return None
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        return None


def request_meta(request: Request) -> audit.RequestMeta:
    return audit.RequestMeta(
        ip=_client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )


SettingsDep = Annotated[Settings, Depends(get_settings_dep)]
DbDep = Annotated[AsyncSession, Depends(get_db)]
MetaDep = Annotated[audit.RequestMeta, Depends(request_meta)]
LimiterDep = Annotated[RateLimiter, Depends(get_rate_limiter)]


async def get_principal(
    db: DbDep,
    settings: SettingsDep,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> Principal:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise AuthenticationError("Missing bearer token")
    return await authenticate_access_token(db, settings, credentials.credentials)


PrincipalDep = Annotated[Principal, Depends(get_principal)]


def apply_rate_limit_headers(response: Response, result: RateLimitResult) -> None:
    response.headers["X-RateLimit-Limit"] = str(result.limit)
    response.headers["X-RateLimit-Remaining"] = str(result.remaining)
    response.headers["X-RateLimit-Reset"] = str(result.reset_after_s)


def raise_if_limited(result: RateLimitResult) -> None:
    if not result.allowed:
        raise RateLimitedError(
            "Too many requests",
            headers={
                "Retry-After": str(result.reset_after_s),
                "X-RateLimit-Limit": str(result.limit),
                "X-RateLimit-Remaining": "0",
                "X-RateLimit-Reset": str(result.reset_after_s),
            },
        )


async def user_rate_limit(
    principal: PrincipalDep, limiter: LimiterDep, settings: SettingsDep, response: Response
) -> Principal:
    """Authenticate and apply the per-user API rate limit."""
    result = await limiter.hit("api", str(principal.user_id), settings.rate_limit_per_minute, 60)
    raise_if_limited(result)
    apply_rate_limit_headers(response, result)
    return principal


CurrentUser = Annotated[Principal, Depends(user_rate_limit)]
