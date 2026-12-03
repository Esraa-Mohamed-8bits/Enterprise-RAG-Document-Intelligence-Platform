"""Reproducibility of the evaluation: the same configuration, re-indexed from scratch,
must give the same retrieval metrics. Real PostgreSQL, Qdrant and fastembed models.

Requires NEXA_TEST_DATABASE_URL, NEXA_TEST_QDRANT_URL and NEXA_TEST_MODELS=1.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import create_async_engine

from app.db.engine import to_async_dsn
from app.db.models import Organization
from app.db.session import make_session_factory
from evaluation.dataset import load_dataset
from evaluation.indexing import IngestVariant, ensure_indexed, vector_index
from evaluation.render import render_corpus
from evaluation.retrieval import RetrievalSpec, run_spec
from tests.api.conftest import DbHelper
from tests.conftest import make_settings

pytestmark = pytest.mark.skipif(
    not (os.getenv("NEXA_TEST_MODELS") and os.getenv("NEXA_TEST_QDRANT_URL")),
    reason="needs NEXA_TEST_MODELS=1 and NEXA_TEST_QDRANT_URL",
)

DOCS = {
    "travel.md": "# Travel policy\n\n## Hotels\n\nThe nightly hotel limit is 150 EUR.\n\n"
    "## Flights\n\nEconomy class is required for flights under six hours.",
    "contract-a.md": "# Supply agreement NX-1\n\n## Fees\n\nThe monthly fee is 12,000 EUR.",
    "contract-b.md": "# Supply agreement NX-2\n\n## Fees\n\nThe monthly fee is 18,500 EUR.",
}
QUESTIONS = [
    ("q1", "single_hop", "What is the hotel limit per night?", "travel.md", "150 EUR"),
    ("q2", "identifier", "What is the monthly fee in NX-2?", "contract-b.md", "18,500 EUR"),
    ("q3", "single_hop", "Which class must be booked for short flights?", "travel.md", "Economy"),
    ("q4", "unanswerable", "What is the parental leave policy?", None, None),
]
VOLATILE = {"latency_ms", "stage_ms"}


def _dataset(root: Path) -> Path:
    (root / "documents").mkdir(parents=True)
    for name, text in DOCS.items():
        (root / "documents" / name).write_text(text)
    rows = [
        {
            "id": qid,
            "question": text,
            "category": category,
            "gold": [{"doc": doc, "quote": quote}] if doc else [],
        }
        for qid, category, text, doc, quote in QUESTIONS
    ]
    (root / "questions.test.jsonl").write_text("\n".join(json.dumps(r) for r in rows))
    return root


def _stable(result: dict[str, Any]) -> list[dict[str, Any]]:
    return [{k: v for k, v in row.items() if k not in VOLATILE} for row in result["per_question"]]


def test_same_config_gives_same_retrieval_metrics(db: DbHelper, tmp_path: Path) -> None:
    settings = make_settings(
        database_url=db.url,
        qdrant_url=os.environ["NEXA_TEST_QDRANT_URL"],
        qdrant_api_key=os.getenv("NEXA_TEST_QDRANT_API_KEY", ""),
    )
    dataset = load_dataset(_dataset(tmp_path / "dataset"))
    files = render_corpus(dataset, tmp_path / "rendered")
    variant = IngestVariant()
    spec = RetrievalSpec(name="default")

    async def main() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        engine = create_async_engine(to_async_dsn(db.url))
        factory = make_session_factory(engine)
        workdir = tmp_path / "work"
        try:
            corpus = await ensure_indexed(
                factory, settings, dataset, files, variant, workdir, log=lambda _: None
            )
            first = await run_spec(spec, corpus, dataset.questions, factory)
            again = await run_spec(spec, corpus, dataset.questions, factory)
            # Re-index from scratch: dropping the org makes ensure_indexed rebuild the
            # collection and re-run the whole ingestion pipeline.
            async with factory() as session:
                await session.execute(
                    delete(Organization).where(Organization.id == corpus.principal.org_id)
                )
                await session.commit()
            rebuilt = await ensure_indexed(
                factory, settings, dataset, files, variant, workdir, log=lambda _: None
            )
            fresh = await run_spec(spec, rebuilt, dataset.questions, factory)
            settings_used = variant.settings(settings, variant.key(dataset), workdir)
            index = vector_index(settings_used, 384)
            await index._client.delete_collection(index.collection)
            await index._client.close()
            return first, again, fresh
        finally:
            await engine.dispose()

    first, again, fresh = asyncio.run(main())
    assert first["gold_location"] == {"exact": 3, "fuzzy": 0, "unlocatable": 0}
    assert first["summary"]["n_scored"] == 3
    assert _stable(first) == _stable(again)  # same index, same query path
    rows, fresh_rows = _stable(first), _stable(fresh)
    for row, fresh_row in zip(rows, fresh_rows, strict=True):
        # Chunk ids differ after re-ingestion; everything measured must not.
        assert row["ranked_docs"] == fresh_row["ranked_docs"]
        for key in row.keys() - {"top_score"}:
            assert row[key] == fresh_row[key], key
        if row["top_score"] is not None:
            assert row["top_score"] == pytest.approx(fresh_row["top_score"], abs=1e-4)
    assert first["summary"]["metrics"] == fresh["summary"]["metrics"]
