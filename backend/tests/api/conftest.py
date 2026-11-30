"""Database-backed API test fixtures.

Set NEXA_TEST_DATABASE_URL to a PostgreSQL URL whose user may CREATE DATABASE.
A throwaway database is created per test session, migrated with Alembic (so the
tests exercise the real migrations), truncated between tests, and dropped at the end.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

import asyncpg
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from app.adapters.fakes import (
    HashEmbedding,
    InMemoryVectorIndex,
    TermFrequencySparse,
    WhitespaceTokenCounter,
)
from app.adapters.reranker import OverlapReranker
from app.adapters.storage import LocalFileStorage
from app.core.security import hash_password
from app.db.engine import to_async_dsn
from app.db.session import make_session_factory
from app.ingestion.pipeline import IngestionDeps, JobOutcome, run_ingestion
from app.llm.fake_provider import FakeLLM
from app.main import create_app
from app.services.rate_limit import InMemoryRateLimiter
from app.wiring import QueryModels
from app.workers.queue import RecordingTaskQueue
from tests.conftest import make_settings

BACKEND_DIR = Path(__file__).resolve().parents[2]
DEFAULT_PASSWORD = "correct-horse-battery-staple"


def _plain_dsn(url: str) -> str:
    return url.replace("postgresql+asyncpg://", "postgresql://", 1)


def alembic_config(database_url: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    cfg.set_main_option("sqlalchemy.url", database_url)
    return cfg


def create_database(admin_url: str, prefix: str) -> str:
    name = f"{prefix}_{uuid.uuid4().hex[:10]}"

    async def _create() -> None:
        conn = await asyncpg.connect(_plain_dsn(admin_url))
        try:
            await conn.execute(f'CREATE DATABASE "{name}"')
        finally:
            await conn.close()

    asyncio.run(_create())
    return make_url(admin_url).set(database=name).render_as_string(hide_password=False)


def drop_database(admin_url: str, url: str) -> None:
    name = make_url(url).database

    async def _drop() -> None:
        conn = await asyncpg.connect(_plain_dsn(admin_url))
        try:
            await conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        finally:
            await conn.close()

    asyncio.run(_drop())


@pytest.fixture(scope="session")
def admin_database_url() -> str:
    url = os.getenv("NEXA_TEST_DATABASE_URL")
    if not url:
        pytest.skip("NEXA_TEST_DATABASE_URL not set (database-backed tests disabled)")
    return url


@pytest.fixture(scope="session")
def database_url(admin_database_url: str) -> Iterator[str]:
    url = create_database(admin_database_url, "nexa_test")
    try:
        command.upgrade(alembic_config(url), "head")
        yield url
    finally:
        drop_database(admin_database_url, url)


def run_sql(database_url: str, sql: str, *args: Any) -> list[asyncpg.Record]:
    async def _run() -> list[asyncpg.Record]:
        conn = await asyncpg.connect(_plain_dsn(database_url))
        try:
            return list(await conn.fetch(sql, *args))
        finally:
            await conn.close()

    return asyncio.run(_run())


@pytest.fixture
def db(database_url: str) -> Iterator[DbHelper]:
    helper = DbHelper(database_url)
    yield helper
    tables = run_sql(
        database_url,
        "SELECT tablename FROM pg_tables "
        "WHERE schemaname='public' AND tablename <> 'alembic_version'",
    )
    names = ", ".join(f'"{t["tablename"]}"' for t in tables)
    run_sql(database_url, f"TRUNCATE {names} RESTART IDENTITY CASCADE")


@pytest.fixture
def api(db: DbHelper, tmp_path: Path) -> Iterator[TestClient]:
    """API client wired to fakes: local storage in tmp, in-memory vector index, and a
    task queue that records jobs (run them with :func:`run_jobs`)."""
    settings = make_settings(
        database_url=db.url,
        max_failed_logins=3,
        login_rate_limit_per_minute=20,
        local_storage_path=str(tmp_path / "storage"),
        chunk_size_tokens=64,
        chunk_overlap_tokens=8,
        heading_prefix_max_tokens=8,
    )
    app = create_app(
        settings,
        dependency_checks=[],
        rate_limiter=InMemoryRateLimiter(clock=lambda: 1_000_000.0),  # one fixed window
        storage=LocalFileStorage(settings.local_storage_path),
        vector_index=InMemoryVectorIndex(),
        task_queue=RecordingTaskQueue(),
        llm=FakeLLM(),
        query_models=QueryModels(
            embedder=HashEmbedding(dimension=32),
            sparse=TermFrequencySparse(),
            reranker=OverlapReranker(),
            counter=WhitespaceTokenCounter(),
        ),
    )
    with TestClient(app) as client:
        yield client


def ingestion_deps(client: TestClient, session_factory: Any) -> IngestionDeps:
    state = client.app.state  # type: ignore[attr-defined]
    return IngestionDeps(
        settings=state.settings,
        session_factory=session_factory,
        storage=state.storage,
        embedder=HashEmbedding(dimension=32),
        sparse=TermFrequencySparse(),
        counter=WhitespaceTokenCounter(),
        index=state.vector_index,
    )


def run_async[T](client: TestClient, body: Callable[[IngestionDeps], Awaitable[T]]) -> T:
    """Run worker-side code against the test database in a fresh event loop."""

    async def main() -> T:
        settings = client.app.state.settings  # type: ignore[attr-defined]
        engine = create_async_engine(to_async_dsn(settings.database_url.get_secret_value()))
        try:
            return await body(ingestion_deps(client, make_session_factory(engine)))
        finally:
            await engine.dispose()

    return asyncio.run(main())


def run_jobs(client: TestClient) -> list[JobOutcome]:
    """Drain recorded ingestion jobs through the real pipeline (like a worker would)."""
    queue: RecordingTaskQueue = client.app.state.task_queue  # type: ignore[attr-defined]
    jobs, queue.ingest[:] = list(queue.ingest), []

    async def body(deps: IngestionDeps) -> list[JobOutcome]:
        return [await run_ingestion(job_id, deps) for job_id in jobs]

    return run_async(client, body)


def llm_of(client: TestClient) -> FakeLLM:
    llm: FakeLLM = client.app.state.llm  # type: ignore[attr-defined]
    return llm


def index_of(client: TestClient) -> InMemoryVectorIndex:
    index: InMemoryVectorIndex = client.app.state.vector_index  # type: ignore[attr-defined]
    return index


# --- Seeding helpers -------------------------------------------------------------------


@dataclass
class SeedUser:
    id: uuid.UUID
    org_id: uuid.UUID
    email: str
    password: str = DEFAULT_PASSWORD


class DbHelper:
    """Direct database access for arranging test state and asserting side effects."""

    _hash_cache: ClassVar[dict[str, str]] = {}

    def __init__(self, url: str) -> None:
        self.url = url

    def sql(self, sql: str, *args: Any) -> list[asyncpg.Record]:
        return run_sql(self.url, sql, *args)

    def org(self, slug: str | None = None) -> uuid.UUID:
        slug = slug or f"org-{uuid.uuid4().hex[:8]}"
        row = self.sql(
            "INSERT INTO organizations (name, slug) VALUES ($1, $2) RETURNING id", slug, slug
        )
        return uuid.UUID(str(row[0]["id"]))

    def user(
        self,
        org_id: uuid.UUID,
        *,
        role: str = "member",
        email: str | None = None,
        password: str = DEFAULT_PASSWORD,
        active: bool = True,
    ) -> SeedUser:
        email = email or f"user-{uuid.uuid4().hex[:8]}@acme.example.com"
        if password not in self._hash_cache:  # argon2 is slow by design; hash once per password
            self._hash_cache[password] = asyncio.run(hash_password(password))
        row = self.sql(
            "INSERT INTO users (org_id, email, full_name, password_hash, org_role, is_active) "
            "VALUES ($1, $2, $3, $4, $5, $6) RETURNING id",
            org_id,
            email,
            email.split("@")[0],
            self._hash_cache[password],
            role,
            active,
        )
        return SeedUser(row[0]["id"], org_id, email, password)

    def workspace(self, org_id: uuid.UUID, name: str | None = None) -> uuid.UUID:
        row = self.sql(
            "INSERT INTO workspaces (org_id, name) VALUES ($1, $2) RETURNING id",
            org_id,
            name or f"ws-{uuid.uuid4().hex[:8]}",
        )
        return uuid.UUID(str(row[0]["id"]))

    def member(self, workspace_id: uuid.UUID, user: SeedUser, role: str) -> None:
        self.sql(
            "INSERT INTO workspace_memberships (workspace_id, user_id, org_id, role) "
            "VALUES ($1, $2, $3, $4)",
            workspace_id,
            user.id,
            user.org_id,
            role,
        )

    def audit_actions(self, org_id: uuid.UUID) -> list[str]:
        rows = self.sql("SELECT action FROM audit_log WHERE org_id = $1 ORDER BY id", org_id)
        return [r["action"] for r in rows]


def login(client: TestClient, user: SeedUser) -> dict[str, str]:
    response = client.post(
        "/api/v1/auth/login", json={"email": user.email, "password": user.password}
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}
