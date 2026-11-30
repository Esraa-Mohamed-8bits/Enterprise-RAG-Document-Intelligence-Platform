from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.health.checks import DependencyCheck, run_checks
from app.main import create_app


def test_liveness(client: TestClient) -> None:
    response = client.get("/api/v1/health/live")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_readiness_ok(client: TestClient) -> None:
    response = client.get("/api/v1/health/ready")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ready"
    assert {c["name"] for c in body["checks"]} == {"postgres", "redis"}


async def _boom() -> None:
    raise ConnectionError("postgresql://user:secret@db:5432 refused")


async def _slow() -> None:
    await asyncio.sleep(5)


async def _ok() -> None:
    return None


def test_readiness_reports_failures_without_leaking_details(settings: Settings) -> None:
    app = create_app(
        settings.model_copy(update={"readiness_timeout_seconds": 0.05}),
        dependency_checks=[
            DependencyCheck("postgres", _boom),
            DependencyCheck("redis", _slow),
            DependencyCheck("qdrant", _ok),
        ],
    )
    with TestClient(app) as client:
        response = client.get("/api/v1/health/ready")
    assert response.status_code == 503
    checks = {c["name"]: c for c in response.json()["checks"]}
    assert (checks["postgres"]["status"], checks["postgres"]["error"]) == (
        "error",
        "ConnectionError",
    )
    assert checks["redis"]["error"] == "timeout"
    assert checks["qdrant"]["status"] == "ok"
    assert "secret" not in response.text


@pytest.mark.asyncio
async def test_checks_run_concurrently() -> None:
    async def sleepy() -> None:
        await asyncio.sleep(0.2)

    loop = asyncio.get_running_loop()
    start = loop.time()
    results = await run_checks([DependencyCheck(f"c{i}", sleepy) for i in range(5)], timeout_s=1)
    assert loop.time() - start < 0.6
    assert all(r.status == "ok" for r in results)
