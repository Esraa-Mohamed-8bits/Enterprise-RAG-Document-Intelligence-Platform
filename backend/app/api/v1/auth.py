from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Cookie, Response, status
from sqlalchemy import select

from app.api.deps import (
    CurrentUser,
    DbDep,
    LimiterDep,
    MetaDep,
    SettingsDep,
    apply_rate_limit_headers,
    raise_if_limited,
)
from app.core.config import Settings
from app.db.models import User, Workspace, WorkspaceMembership
from app.schemas.identity import (
    ChangePasswordRequest,
    LoginRequest,
    MeResponse,
    MeWorkspace,
    OrgOut,
    TokenResponse,
)
from app.services import auth as auth_service
from app.services import users as user_service

router = APIRouter(prefix="/auth", tags=["auth"])

REFRESH_COOKIE = "nexa_refresh"
RefreshCookie = Annotated[str | None, Cookie(alias=REFRESH_COOKIE)]


def _cookie_path(settings: Settings) -> str:
    # Scope the refresh cookie to the auth endpoints: it is never sent to other routes.
    return f"{settings.api_prefix}/auth"


def _set_refresh_cookie(
    response: Response, settings: Settings, tokens: auth_service.IssuedTokens
) -> None:
    response.set_cookie(
        REFRESH_COOKIE,
        tokens.refresh_token,
        max_age=settings.jwt_refresh_ttl_seconds,
        path=_cookie_path(settings),
        httponly=True,
        secure=settings.cookie_secure,
        samesite="strict",
    )


def _clear_refresh_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(
        REFRESH_COOKIE,
        path=_cookie_path(settings),
        httponly=True,
        secure=settings.cookie_secure,
        samesite="strict",
    )


@router.post("/login", response_model=TokenResponse, summary="Log in with email and password")
async def login(
    body: LoginRequest,
    response: Response,
    db: DbDep,
    settings: SettingsDep,
    limiter: LimiterDep,
    meta: MetaDep,
) -> TokenResponse:
    limit = settings.login_rate_limit_per_minute
    # Per client IP (spraying many accounts) and per account (guessing one password).
    by_ip = await limiter.hit("login_ip", meta.ip or "unknown", limit * 3, 60)
    raise_if_limited(by_ip)
    by_account = await limiter.hit("login_account", body.email.lower(), limit, 60)
    raise_if_limited(by_account)
    apply_rate_limit_headers(response, by_account)

    tokens = await auth_service.login(
        db, settings, email=body.email, password=body.password, meta=meta
    )
    _set_refresh_cookie(response, settings, tokens)
    return TokenResponse(access_token=tokens.access_token, expires_in=tokens.expires_in)


@router.post("/refresh", response_model=TokenResponse, summary="Rotate the refresh token")
async def refresh(
    response: Response,
    db: DbDep,
    settings: SettingsDep,
    limiter: LimiterDep,
    meta: MetaDep,
    refresh_token: RefreshCookie = None,
) -> TokenResponse:
    raise_if_limited(
        await limiter.hit(
            "refresh_ip", meta.ip or "unknown", settings.login_rate_limit_per_minute * 6, 60
        )
    )
    tokens = await auth_service.refresh(db, settings, refresh_token=refresh_token, meta=meta)
    _set_refresh_cookie(response, settings, tokens)
    return TokenResponse(access_token=tokens.access_token, expires_in=tokens.expires_in)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT, summary="Revoke the session")
async def logout(
    db: DbDep, settings: SettingsDep, meta: MetaDep, refresh_token: RefreshCookie = None
) -> Response:
    await auth_service.logout(db, refresh_token=refresh_token, meta=meta)
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    _clear_refresh_cookie(response, settings)
    return response


@router.get("/me", response_model=MeResponse, summary="The current user and their workspaces")
async def me(principal: CurrentUser, db: DbDep) -> MeResponse:
    org = await user_service.get_org(db, principal)
    user = await db.get(User, principal.user_id)
    assert user is not None
    rows = (
        await db.execute(
            select(Workspace.id, Workspace.name, WorkspaceMembership.role)
            .join(WorkspaceMembership, WorkspaceMembership.workspace_id == Workspace.id)
            .where(
                WorkspaceMembership.user_id == principal.user_id, Workspace.archived_at.is_(None)
            )
            .order_by(Workspace.name)
        )
    ).all()
    return MeResponse(
        id=user.id,
        email=user.email,
        full_name=user.full_name,
        org_role=user.org_role,
        org=OrgOut.model_validate(org),
        workspaces=[MeWorkspace(id=r.id, name=r.name, role=r.role) for r in rows],
    )


@router.post(
    "/change-password", status_code=status.HTTP_204_NO_CONTENT, summary="Change own password"
)
async def change_password(
    body: ChangePasswordRequest,
    principal: CurrentUser,
    db: DbDep,
    settings: SettingsDep,
    meta: MetaDep,
) -> Response:
    await auth_service.change_password(
        db,
        settings,
        principal,
        current_password=body.current_password,
        new_password=body.new_password,
        meta=meta,
    )
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    _clear_refresh_cookie(response, settings)  # all sessions were revoked
    return response
