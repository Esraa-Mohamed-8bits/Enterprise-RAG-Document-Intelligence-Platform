"""End-to-end ingestion with real components: PostgreSQL, Qdrant, fastembed models, the
Hugging Face tokenizer, Tesseract OCR and the actual Celery task code (eager mode).

Requires NEXA_TEST_DATABASE_URL, NEXA_TEST_QDRANT_URL (+ NEXA_TEST_QDRANT_API_KEY) and
NEXA_TEST_MODELS=1 (models are downloaded on first run).
"""

from __future__ import annotations

import io
import os
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader, PdfWriter

from app.core.config import get_settings
from app.domain.retrieval import AccessScope, MetadataFilter, ScoredChunk
from app.ingestion.extractors.ocr import tesseract_available
from app.main import create_app
from app.services.rate_limit import InMemoryRateLimiter
from app.workers.queue import RecordingTaskQueue
from tests.api.conftest import DbHelper, login, run_sql
from tests.conftest import TEST_JWT_SECRET
from tests.docgen import docx_bytes, scanned_pdf, text_pdf

pytestmark = pytest.mark.skipif(
    not (os.getenv("NEXA_TEST_MODELS") and os.getenv("NEXA_TEST_QDRANT_URL"))
    or not tesseract_available(),
    reason="needs NEXA_TEST_MODELS=1, NEXA_TEST_QDRANT_URL and tesseract",
)


def _merge(*pdfs: bytes, outline: list[tuple[str, int]]) -> bytes:
    writer = PdfWriter()
    for data in pdfs:
        for page in PdfReader(io.BytesIO(data)).pages:
            writer.add_page(page)
    for title, page_index in outline:  # merging drops bookmarks; re-create them
        writer.add_outline_item(title=title, page_number=page_index)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


@pytest.fixture
def real_env(db: DbHelper, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    prefix = f"e2e{uuid.uuid4().hex[:8]}"
    env = {
        "NEXA_ENVIRONMENT": "test",
        "NEXA_DATABASE_URL": db.url,
        "NEXA_REDIS_URL": os.getenv("NEXA_TEST_REDIS_URL", "redis://localhost:6379/0"),
        "NEXA_JWT_SECRET": TEST_JWT_SECRET,
        "NEXA_LLM_PROVIDER": "fake",
        "NEXA_QDRANT_URL": os.environ["NEXA_TEST_QDRANT_URL"],
        "NEXA_QDRANT_API_KEY": os.getenv("NEXA_TEST_QDRANT_API_KEY", ""),
        "NEXA_QDRANT_COLLECTION_PREFIX": prefix,
        "NEXA_LOCAL_STORAGE_PATH": str(tmp_path / "storage"),
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()
    yield prefix
    get_settings.cache_clear()


def test_real_pipeline_and_retrieval(db: DbHelper, real_env: str) -> None:
    from app.workers.celery_app import celery_app
    from app.workers.tasks import _models, ingest_document

    celery_app.conf.task_always_eager = True
    settings = get_settings()
    org = db.org()
    user = db.user(org)
    ws, other_ws = db.workspace(org, "Ops"), db.workspace(org, "Other")
    db.member(ws, user, "editor")
    db.member(other_ws, user, "editor")

    policy_pdf = _merge(
        text_pdf(
            [
                "Travel Policy\nEmployees must book economy class for flights under six hours.",
                "Hotels\nThe nightly hotel limit is 150 EUR in most cities.\n"
                "In London, Paris and New York the limit is 220 EUR per night.",
            ],
        ),
        scanned_pdf(["INVOICE 2024-117", "Total amount due: 4,250 EUR", "Payment terms: 30 days"]),
        outline=[("Travel Policy", 0), ("Hotels", 1), ("Invoices", 2)],
    )
    handbook = docx_bytes(
        [("h1", "Leave"), ("p", "Employees receive 25 days of paid annual leave.")]
    )

    queue = RecordingTaskQueue()
    app = create_app(
        settings,
        dependency_checks=[],
        rate_limiter=InMemoryRateLimiter(clock=lambda: 0.0),
        task_queue=queue,
    )
    with TestClient(app) as api:
        headers = login(api, user)
        for name, data, target in (
            ("policy.pdf", policy_pdf, ws),
            ("handbook.docx", handbook, other_ws),
        ):
            r = api.post(
                f"/api/v1/workspaces/{target}/documents",
                headers=headers,
                files={"file": (name, data)},
            )
            assert r.status_code == 202, r.text

        # Run the real Celery task code (eagerly) for each queued job.
        outcomes = [ingest_document.apply(args=[str(job_id)]).get() for job_id in queue.ingest]
        assert outcomes == ["succeeded", "succeeded"]

        docs = {
            d["original_filename"]: d
            for d in api.get(f"/api/v1/workspaces/{ws}/documents", headers=headers).json()["items"]
        }
        policy = docs["policy.pdf"]
        assert policy["status"] == "indexed" and policy["page_count"] == 3

        # Query side through the real API: fastembed query embedding, BM25, the MiniLM
        # cross-encoder and the BGE tokenizer (the answer LLM is the fake provider).
        hit = api.post(
            "/api/v1/search",
            headers=headers,
            json={
                "query": "What is the hotel limit per night in London?",
                "workspace_ids": [str(ws)],
            },
        ).json()
        assert "220 EUR" in hit["results"][0]["excerpt"], hit
        assert hit["results"][0]["scores"]["rerank"] is not None
        keyword = api.post(
            "/api/v1/search", headers=headers, json={"query": "INVOICE 2024-117"}
        ).json()
        assert "INVOICE 2024-117" in keyword["results"][0]["excerpt"]
        conversation = api.post(
            "/api/v1/conversations", headers=headers, json={"workspace_id": str(ws)}
        ).json()
        answer = api.post(
            f"/api/v1/conversations/{conversation['id']}/messages",
            headers=headers,
            # Phrased like the source sentence: the fake LLM answers by word overlap.
            json={"content": "In London, what is the limit per night?"},
        ).json()
        assert answer["status"] == "answered" and "220 EUR" in answer["answer_markdown"]
        assert answer["evidence"] and answer["citations"][0]["section_path"] == ["Hotels"]

    chunks = run_sql(
        db.url, "SELECT id, text, page_start, page_end, section_path, ocr_confidence FROM chunks"
    )
    by_id = {r["id"]: r for r in chunks}
    scanned = [r for r in chunks if "INVOICE 2024-117" in r["text"]]
    assert len(scanned) == 1 and scanned[0]["ocr_confidence"] > 0.7
    assert (scanned[0]["page_start"], scanned[0]["section_path"]) == (3, ["Invoices"])
    job = run_sql(db.url, "SELECT metrics FROM ingestion_jobs WHERE document_version = 1 LIMIT 1")[
        0
    ]
    assert '"ocr_pages"' in job["metrics"]

    dense_model, sparse_model, _ = _models(settings)
    from app.wiring import build_vector_index

    async def search() -> dict[str, list[ScoredChunk]]:
        index = build_vector_index(settings, dense_dimension=dense_model.dimension)
        scope = AccessScope(org_id=org, user_id=user.id, workspace_ids=frozenset({ws}))
        try:
            return {
                "dense": await index.search_dense(
                    dense_model.embed_query("What is the hotel limit per night in London?"),
                    scope,
                    MetadataFilter(),
                    3,
                ),
                "sparse": await index.search_sparse(
                    sparse_model.encode_query("INVOICE 2024-117"), scope, MetadataFilter(), 3
                ),
                "leave": await index.search_dense(
                    dense_model.embed_query("How many days of annual leave?"),
                    scope,
                    MetadataFilter(),
                    3,
                ),
            }
        finally:
            await index._client.delete_collection(index.collection)
            await index._client.close()

    import asyncio

    results = asyncio.run(search())
    top_dense = by_id[results["dense"][0].chunk.chunk_id]
    assert "220 EUR" in top_dense["text"] and top_dense["section_path"] == ["Hotels"]
    top_sparse = by_id[results["sparse"][0].chunk.chunk_id]
    assert (
        "INVOICE 2024-117" in top_sparse["text"]
    )  # keyword match found text that only exists in a scan
    # The handbook lives in another workspace: not retrievable with this scope.
    assert all("annual leave" not in by_id[h.chunk.chunk_id]["text"] for h in results["leave"])
