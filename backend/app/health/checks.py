"""Dependency readiness checks.

Readiness (``/health/ready``) runs every registered check concurrently with a
timeout; liveness (``/health/live``) never touches dependencies so that a slow
database cannot cause the orchestrator to restart healthy API containers.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Literal

import httpx
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

CheckStatus = Literal["ok", "error"]
ProbeFn = Callable[[], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class DependencyCheck:
    name: str
    probe: ProbeFn


@dataclass(frozen=True, slots=True)
class CheckResult:
    name: str
    status: CheckStatus
    latency_ms: float
    error: str | None = None


async def _run_one(check: DependencyCheck, timeout_s: float) -> CheckResult:
    start = time.perf_counter()
    try:
        await asyncio.wait_for(check.probe(), timeout=timeout_s)
    except TimeoutError:
        return CheckResult(check.name, "error", _elapsed(start), "timeout")
    except Exception as exc:  # report the failure class only; messages may contain DSNs
        return CheckResult(check.name, "error", _elapsed(start), type(exc).__name__)
    return CheckResult(check.name, "ok", _elapsed(start))


def _elapsed(start: float) -> float:
    return round((time.perf_counter() - start) * 1000, 2)


async def run_checks(checks: Sequence[DependencyCheck], timeout_s: float) -> list[CheckResult]:
    return list(await asyncio.gather(*(_run_one(c, timeout_s) for c in checks)))


# --- Concrete probes ---------------------------------------------------------


def postgres_check(engine: AsyncEngine) -> DependencyCheck:
    async def probe() -> None:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))

    return DependencyCheck("postgres", probe)


def redis_check(client: Redis) -> DependencyCheck:
    async def probe() -> None:
        if not await client.ping():
            raise ConnectionError("redis ping returned false")

    return DependencyCheck("redis", probe)


def qdrant_check(client: httpx.AsyncClient) -> DependencyCheck:
    async def probe() -> None:
        response = await client.get("/readyz")
        response.raise_for_status()

    return DependencyCheck("qdrant", probe)
