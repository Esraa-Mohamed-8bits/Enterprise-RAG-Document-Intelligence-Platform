"""Ingestion pipeline against real PostgreSQL with in-memory index and fake embeddings."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.ingestion.maintenance import reconcile, run_purge
from app.ingestion.pipeline import IngestionDeps, JobOutcome, run_ingestion
from app.workers.queue import RecordingTaskQueue
from tests.api.conftest import DbHelper, SeedUser, index_of, login, run_async, run_jobs
from tests.docgen import encrypted_pdf, text_pdf

POLICY = (
    "# Travel Policy\n\n## Flights\n\nEconomy class is required for flights under six hours. "
    "Business class needs director approval.\n\n## Hotels\n\nThe nightly hotel limit is 150 EUR "
    "in most cities and 220 EUR in London, Paris and New York."
)


@dataclass
class Ctx:
    user: SeedUser
    ws: uuid.UUID
    headers: dict[str, str]


@pytest.fixture
def ctx(api: TestClient, db: DbHelper) -> Ctx:
    org = db.org()
    user = db.user(org, role="admin")
    ws = db.workspace(org, "Ops")
    db.member(ws, user, "admin")
    return Ctx(user, ws, login(api, user))


def upload(api: TestClient, ctx: Ctx, name: str, data: bytes, **form: str) -> dict[str, object]:
    response = api.post(
        f"/api/v1/workspaces/{ctx.ws}/documents",
        headers=ctx.headers,
        files={"file": (name, data)},
        data=form,
    )
    assert response.status_code == 202, response.text
    body: dict[str, object] = response.json()
    return body


def doc(api: TestClient, ctx: Ctx, doc_id: object) -> dict[str, object]:
    body: dict[str, object] = api.get(f"/api/v1/documents/{doc_id}", headers=ctx.headers).json()
    return body


def test_upload_to_indexed(api: TestClient, db: DbHelper, ctx: Ctx) -> None:
    created = upload(api, ctx, "travel.md", POLICY.encode(), title="Travel policy", tags="Finance")
    assert created["status"] == "queued" and created["current_version"] == 0
    assert created["processing"]["job_status"] == "queued"  # type: ignore[index]

    assert run_jobs(api) == [JobOutcome.SUCCEEDED]
    indexed = doc(api, ctx, created["id"])
    assert indexed["status"] == "indexed" and indexed["current_version"] == 1
    processing = indexed["processing"]
    assert processing["job_status"] == "succeeded" and processing["progress"] == 1.0  # type: ignore[index]

    rows = db.sql("SELECT chunk_index, section_path, text FROM chunks ORDER BY chunk_index")
    assert len(rows) >= 2
    assert all(r["section_path"][0] == "Travel Policy" for r in rows)
    assert any("150 EUR" in r["text"] for r in rows)
    assert index_of(api).points and len(index_of(api).points) == len(rows)
    job = db.sql("SELECT metrics, pipeline_config FROM ingestion_jobs")[0]
    assert '"chunks"' in job["metrics"] and '"chunk_size_tokens": 64' in job["pipeline_config"]


def test_rerunning_a_finished_job_is_a_no_op(api: TestClient, db: DbHelper, ctx: Ctx) -> None:
    created = upload(api, ctx, "travel.md", POLICY.encode())
    queue: RecordingTaskQueue = api.app.state.task_queue  # type: ignore[attr-defined]
    job_id = queue.ingest[0]
    run_jobs(api)
    before = dict(index_of(api).points)
    # Redelivery of the same task (e.g. acks_late after a network blip).
    assert run_async(api, lambda deps: run_ingestion(job_id, deps)) is JobOutcome.SKIPPED
    assert index_of(api).points == before
    assert doc(api, ctx, created["id"])["current_version"] == 1


def test_crash_after_index_write_recovers_without_duplicates(
    api: TestClient, db: DbHelper, ctx: Ctx
) -> None:
    created = upload(api, ctx, "travel.md", POLICY.encode())
    queue: RecordingTaskQueue = api.app.state.task_queue  # type: ignore[attr-defined]
    job_id = queue.ingest[0]

    # Attempt 1: the index write fails (e.g. Qdrant unreachable) -> retry scheduled.
    index_of(api).fail_next_upsert = ConnectionError("qdrant down")
    assert run_async(api, lambda deps: run_ingestion(job_id, deps)) is JobOutcome.RETRY
    state = db.sql("SELECT status, attempt, error_code FROM ingestion_jobs")[0]
    assert (state["status"], state["attempt"], state["error_code"]) == ("queued", 1, "transient")
    # Chunks of the unfinished version exist, but the document is not visible yet.
    assert doc(api, ctx, created["id"])["current_version"] == 0

    # Attempt 2 succeeds and produces exactly one copy of everything.
    assert run_async(api, lambda deps: run_ingestion(job_id, deps)) is JobOutcome.SUCCEEDED
    chunks = db.sql("SELECT count(*) AS n FROM chunks")[0]["n"]
    assert len(index_of(api).points) == chunks
    assert db.sql("SELECT attempt FROM ingestion_jobs")[0]["attempt"] == 2


def test_killed_worker_is_recovered_after_lease_expiry(
    api: TestClient, db: DbHelper, ctx: Ctx
) -> None:
    created = upload(api, ctx, "travel.md", POLICY.encode())
    queue: RecordingTaskQueue = api.app.state.task_queue  # type: ignore[attr-defined]
    job_id = queue.ingest[0]
    # Simulate a worker that claimed the job and died (process killed, no cleanup).
    db.sql("UPDATE ingestion_jobs SET status='running', attempt=1, started_at=now()")
    assert (
        run_async(api, lambda deps: run_ingestion(job_id, deps)) is JobOutcome.SKIPPED
    )  # lease still held

    db.sql("UPDATE ingestion_jobs SET started_at = now() - interval '2 hours'")
    queue.ingest.clear()  # the dead worker had consumed the original message
    report = run_async(
        api,
        lambda deps: reconcile(
            session_factory=deps.session_factory, queue=queue, lease_seconds=1800
        ),
    )
    assert report.expired_leases == 1 and job_id in queue.ingest
    assert run_jobs(api) == [JobOutcome.SUCCEEDED]
    assert doc(api, ctx, created["id"])["status"] == "indexed"


def test_permanent_failure(api: TestClient, db: DbHelper, ctx: Ctx) -> None:
    created = upload(api, ctx, "minutes.pdf", encrypted_pdf())
    assert run_jobs(api) == [JobOutcome.FAILED]
    failed = doc(api, ctx, created["id"])
    assert failed["status"] == "failed" and failed["error_code"] == "encrypted_pdf"
    assert failed["error_message"] == "The PDF is password-protected"
    assert index_of(api).points == {}


def test_attempts_are_capped(api: TestClient, db: DbHelper, ctx: Ctx) -> None:
    created = upload(api, ctx, "travel.md", POLICY.encode())
    queue: RecordingTaskQueue = api.app.state.task_queue  # type: ignore[attr-defined]
    job_id = queue.ingest[0]
    outcomes = []
    for _ in range(4):
        index_of(api).fail_next_upsert = ConnectionError("down")
        outcomes.append(run_async(api, lambda deps: run_ingestion(job_id, deps)))
    assert outcomes == [JobOutcome.RETRY, JobOutcome.RETRY, JobOutcome.FAILED, JobOutcome.SKIPPED]
    assert doc(api, ctx, created["id"])["error_code"] == "internal_error"


def test_reindex_serves_old_version_until_new_one_is_ready(
    api: TestClient, db: DbHelper, ctx: Ctx
) -> None:
    created = upload(api, ctx, "travel.md", POLICY.encode())
    run_jobs(api)
    v1_points = set(index_of(api).points)

    response = api.post(f"/api/v1/documents/{created['id']}/reindex", headers=ctx.headers)
    assert response.status_code == 202
    assert (
        api.post(f"/api/v1/documents/{created['id']}/reindex", headers=ctx.headers).status_code
        == 409
    )
    during = doc(api, ctx, created["id"])
    assert during["status"] == "indexed" and during["current_version"] == 1  # still served

    assert run_jobs(api) == [JobOutcome.SUCCEEDED]
    after = doc(api, ctx, created["id"])
    assert after["current_version"] == 2
    versions = {c.document_version for c, _, _ in index_of(api).points.values()}
    assert versions == {2} and not (set(index_of(api).points) & v1_points)
    assert {r["document_version"] for r in db.sql("SELECT document_version FROM chunks")} == {2}


def test_deletion_during_processing_discards_the_work(
    api: TestClient, db: DbHelper, ctx: Ctx
) -> None:
    created = upload(api, ctx, "travel.md", POLICY.encode())
    queue: RecordingTaskQueue = api.app.state.task_queue  # type: ignore[attr-defined]
    job_id = queue.ingest[0]

    async def delete_mid_flight(deps: IngestionDeps) -> JobOutcome:
        original = deps.index.upsert

        async def upsert_then_delete(*args: object) -> None:
            await original(*args)  # type: ignore[arg-type]
            async with deps.session_factory() as session:
                await session.execute(
                    text("UPDATE documents SET status='deleting', deleted_at=now()")
                )
                await session.commit()

        deps.index.upsert = upsert_then_delete  # type: ignore[method-assign,assignment]
        return await run_ingestion(job_id, deps)

    assert run_async(api, delete_mid_flight) is JobOutcome.SKIPPED
    assert index_of(api).points == {}
    assert db.sql("SELECT count(*) AS n FROM chunks")[0]["n"] == 0
    assert db.sql("SELECT status FROM ingestion_jobs")[0]["status"] == "cancelled"
    assert created["id"]


def test_acl_change_while_processing_is_applied_at_activation(
    api: TestClient, db: DbHelper, ctx: Ctx
) -> None:
    upload(api, ctx, "travel.md", POLICY.encode())
    queue: RecordingTaskQueue = api.app.state.task_queue  # type: ignore[attr-defined]
    job_id = queue.ingest[0]

    async def restrict_mid_flight(deps: IngestionDeps) -> JobOutcome:
        original = deps.index.upsert

        async def upsert_then_restrict(*args: object) -> None:
            await original(*args)  # type: ignore[arg-type]
            async with deps.session_factory() as session:
                await session.execute(
                    text("UPDATE documents SET acl_mode='restricted', tags='{secret}'")
                )
                await session.commit()

        deps.index.upsert = upsert_then_restrict  # type: ignore[method-assign,assignment]
        return await run_ingestion(job_id, deps)

    assert run_async(api, restrict_mid_flight) is JobOutcome.SUCCEEDED
    chunks = [c for c, _, _ in index_of(api).points.values()]
    assert chunks and all(c.restricted and c.tags == ("secret",) for c in chunks)


def test_purge_removes_everything(
    api: TestClient, db: DbHelper, ctx: Ctx, tmp_path: object
) -> None:
    created = upload(api, ctx, "travel.md", POLICY.encode())
    run_jobs(api)
    storage = api.app.state.storage  # type: ignore[attr-defined]
    key = db.sql("SELECT storage_key FROM documents")[0]["storage_key"]
    assert run_async(api, lambda deps: storage.exists(key))

    assert api.delete(f"/api/v1/documents/{created['id']}", headers=ctx.headers).status_code == 202
    queue: RecordingTaskQueue = api.app.state.task_queue  # type: ignore[attr-defined]
    assert queue.purge == [uuid.UUID(str(created["id"]))]
    # Invisible immediately, before the purge ran.
    assert api.get(f"/api/v1/documents/{created['id']}", headers=ctx.headers).status_code == 404

    document_id = queue.purge[0]
    purged = run_async(
        api,
        lambda deps: run_purge(
            document_id,
            session_factory=deps.session_factory,
            index=deps.index,
            storage=deps.storage,
        ),
    )
    assert purged
    assert index_of(api).points == {}
    assert db.sql("SELECT count(*) AS n FROM chunks")[0]["n"] == 0
    assert db.sql("SELECT count(*) AS n FROM documents")[0]["n"] == 0
    assert not run_async(api, lambda deps: storage.exists(key))
    assert "document.purge" in db.audit_actions(ctx.user.org_id)
    # The same bytes can be uploaded again afterwards.
    upload(api, ctx, "travel.md", POLICY.encode())


def test_purge_refuses_live_documents(api: TestClient, db: DbHelper, ctx: Ctx) -> None:
    created = upload(api, ctx, "travel.md", POLICY.encode())
    run_jobs(api)
    document_id = uuid.UUID(str(created["id"]))
    purged = run_async(
        api,
        lambda deps: run_purge(
            document_id,
            session_factory=deps.session_factory,
            index=deps.index,
            storage=deps.storage,
        ),
    )
    assert purged is False and len(index_of(api).points) > 0


def test_reconciler_requeues_lost_messages(api: TestClient, db: DbHelper, ctx: Ctx) -> None:
    created = upload(api, ctx, "a.md", POLICY.encode())
    queue: RecordingTaskQueue = api.app.state.task_queue  # type: ignore[attr-defined]
    queue.ingest.clear()  # the broker lost the message
    db.sql("UPDATE ingestion_jobs SET created_at = now() - interval '1 hour'")
    db.sql("UPDATE documents SET created_at = now()")
    stuck = upload(api, ctx, "b.md", b"Different content entirely.")
    queue.ingest.clear()
    api.delete(f"/api/v1/documents/{stuck['id']}", headers=ctx.headers)
    queue.purge.clear()
    db.sql(
        "UPDATE documents SET deleted_at = now() - interval '1 hour' WHERE id = $1",
        uuid.UUID(str(stuck["id"])),
    )

    report = run_async(
        api,
        lambda deps: reconcile(
            session_factory=deps.session_factory, queue=queue, lease_seconds=1800
        ),
    )
    assert report.requeued_jobs == 1 and report.purges_retried == 1
    assert queue.purge == [uuid.UUID(str(stuck["id"]))]
    assert run_jobs(api) == [JobOutcome.SUCCEEDED]
    assert doc(api, ctx, created["id"])["status"] == "indexed"


def test_pdf_pages_and_outline_end_to_end(api: TestClient, db: DbHelper, ctx: Ctx) -> None:
    pdf = text_pdf(
        ["Scope\nThis policy covers all staff.", "Retention\nRecords are kept for seven years."],
        outline=[("Scope", 0), ("Retention", 1)],
    )
    created = upload(api, ctx, "records.pdf", pdf)
    run_jobs(api)
    content = api.get(f"/api/v1/documents/{created['id']}/content", headers=ctx.headers).json()
    by_page = {c["page_start"]: c for c in content["chunks"]}
    assert by_page[2]["section_path"] == ["Retention"] and "seven years" in by_page[2]["text"]
    page2 = api.get(
        f"/api/v1/documents/{created['id']}/content", headers=ctx.headers, params={"page": 2}
    ).json()
    assert [c["page_start"] for c in page2["chunks"]] == [2]
    assert doc(api, ctx, created["id"])["page_count"] == 2
