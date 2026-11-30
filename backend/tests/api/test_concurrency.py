"""Concurrency guards that cannot be exercised by sequential HTTP calls."""

from __future__ import annotations

import asyncio
import uuid

from sqlalchemy.ext.asyncio import create_async_engine

from app.core.errors import AppError
from app.db.engine import to_async_dsn
from app.db.models import OrgRole
from app.db.session import make_session_factory
from app.services import audit
from app.services.authz import Principal
from app.services.users import update_user
from tests.api.conftest import DbHelper


def test_owners_demoting_each_other_concurrently_keep_one_owner(db: DbHelper) -> None:
    org = db.org()
    a = db.user(org, role="owner")
    b = db.user(org, role="owner")
    meta = audit.RequestMeta(ip=None, user_agent=None)

    async def scenario() -> list[object]:
        engine = create_async_engine(to_async_dsn(db.url))
        factory = make_session_factory(engine)

        async def demote(actor_id: uuid.UUID, actor_email: str, target_id: uuid.UUID) -> object:
            principal = Principal(
                user_id=actor_id, org_id=org, org_role=OrgRole.OWNER, email=actor_email
            )
            async with factory() as session:
                return await update_user(
                    session,
                    principal,
                    target_id,
                    full_name=None,
                    org_role=OrgRole.ADMIN,
                    is_active=None,
                    meta=meta,
                )

        try:
            return list(
                await asyncio.gather(
                    demote(a.id, a.email, b.id), demote(b.id, b.email, a.id), return_exceptions=True
                )
            )
        finally:
            await engine.dispose()

    results = asyncio.run(scenario())
    failures = [r for r in results if isinstance(r, Exception)]
    assert len(failures) == 1 and isinstance(failures[0], AppError), results
    owners = db.sql("SELECT count(*) AS n FROM users WHERE org_id = $1 AND org_role = 'owner'", org)
    assert owners[0]["n"] == 1
