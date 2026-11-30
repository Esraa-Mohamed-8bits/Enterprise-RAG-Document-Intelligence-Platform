from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.health.checks import DependencyCheck
from app.main import create_app

TEST_JWT_SECRET = "test-only-jwt-secret-value-0123456789abcdef"


def make_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "environment": "test",
        "database_url": "postgresql://user:pw@localhost:5432/nexadocs_test",
        "redis_url": "redis://localhost:6379/15",
        "jwt_secret": TEST_JWT_SECRET,
        "llm_provider": "fake",
        "log_json": True,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


async def _ok() -> None:
    return None


@pytest.fixture
def settings() -> Settings:
    return make_settings()


@pytest.fixture
def ok_checks() -> list[DependencyCheck]:
    return [DependencyCheck("postgres", _ok), DependencyCheck("redis", _ok)]


@pytest.fixture
def app(settings: Settings, ok_checks: list[DependencyCheck]) -> FastAPI:
    return create_app(settings, dependency_checks=ok_checks)


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client
