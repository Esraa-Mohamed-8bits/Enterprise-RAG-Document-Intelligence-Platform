"""Readiness against real PostgreSQL and Redis (run in CI with service containers).

Enable with NEXA_RUN_INTEGRATION=1 plus NEXA_DATABASE_URL / NEXA_REDIS_URL.
"""

from __future__ import annotations

import os

import pytest
from redis.asyncio import Redis

from app.core.config import Settings
from app.db.engine import create_engine
from app.health.checks import postgres_check, redis_check, run_checks

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(os.getenv("NEXA_RUN_INTEGRATION") != "1", reason="integration disabled"),
]


async def test_postgres_and_redis_ready() -> None:
    settings = Settings(_env_file=None)
    engine = create_engine(settings)
    redis = Redis.from_url(settings.redis_url.get_secret_value())
    try:
        results = await run_checks([postgres_check(engine), redis_check(redis)], timeout_s=5)
    finally:
        await redis.aclose()
        await engine.dispose()
    assert [(r.name, r.status) for r in results] == [("postgres", "ok"), ("redis", "ok")], results
