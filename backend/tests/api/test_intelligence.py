from __future__ import annotations

import json
import uuid

import pytest
from fastapi.testclient import TestClient

from app.answering import intelligence
from tests.api.conftest import DbHelper, SeedUser, llm_of, login, run_jobs

CONTRACT = "\n\n".join(
    [
        "# Supplier Agreement",
        "## Parties\n\nThis agreement is between Acme Corp and Example Industrial Ltd.",
        "## Term\n\nThe agreement starts on 1 May 2024 and runs for 24 months.",
        "## Fees\n\nThe monthly fee is 4250 EUR payable within 30 days.",
        "## Termination\n\nEither party may terminate with ninety days written notice.",
    ]
)


@pytest.fixture
def doc(api: TestClient, db: DbHelper) -> tuple[str, SeedUser, SeedUser]:
    org = db.org()
    owner, outsider = db.user(org), db.user(org)
    ws = db.workspace(org, "Legal")
    db.member(ws, owner, "editor")
    r = api.post(
        f"/api/v1/workspaces/{ws}/documents",
        headers=login(api, owner),
        files={"file": ("contract.md", CONTRACT.encode())},
    )
    run_jobs(api)
    return r.json()["id"], owner, outsider


def test_summarize_single_pass(api: TestClient, doc: tuple[str, SeedUser, SeedUser]) -> None:
    doc_id, owner, _ = doc
    response = api.post(
        f"/api/v1/documents/{doc_id}/summarize",
        headers=login(api, owner),
        json={"style": "bullets"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["llm_calls"] == 1 and body["truncated"] is False
    assert "[S1]" in body["summary_markdown"] and body["citations"][0]["ordinal"] == 1
    assert body["unsupported_citations_removed"] == 0


def test_summarize_map_reduce_keeps_global_citations(
    api: TestClient, doc: tuple[str, SeedUser, SeedUser], monkeypatch: pytest.MonkeyPatch
) -> None:
    doc_id, owner, _ = doc
    monkeypatch.setattr(intelligence, "MAP_GROUP_TOKENS", 20)  # force several map calls
    llm = llm_of(api)
    llm.script(
        "summarize_reduce",
        json.dumps({"summary": "Overview [S1] with fees [S3] and an invented claim [S99]."}),
    )
    body = api.post(
        f"/api/v1/documents/{doc_id}/summarize", headers=login(api, owner), json={}
    ).json()
    maps = [r for r in llm.requests if r.purpose == "summarize_map"]
    assert len(maps) >= 2 and body["llm_calls"] == len(maps) + 1
    # Map calls number chunks globally, so the second map sees S2+ (not S1 again).
    assert 'id="S1"' in maps[0].messages[0].content and 'id="S1"' not in maps[1].messages[0].content
    assert body["summary_markdown"] == "Overview [S1] with fees [S3] and an invented claim."
    assert [c["ordinal"] for c in body["citations"]] == [1, 3] and body[
        "unsupported_citations_removed"
    ] == 1


def test_extract_with_citations(api: TestClient, doc: tuple[str, SeedUser, SeedUser]) -> None:
    doc_id, owner, _ = doc
    llm_of(api).script("extract", json.dumps({
        "data": {"supplier": "Example Industrial Ltd", "monthly_fee": 4250, "currency": "EUR", "renewal": None},
        "citations": [{"field": "supplier", "source": "S1"}, {"field": "monthly_fee", "source": "S42"}],
    }))  # fmt: skip
    schema = {
        "type": "object",
        "properties": {
            "supplier": {"type": "string"},
            "monthly_fee": {"type": "number"},
            "currency": {"type": "string", "enum": ["EUR", "USD"]},
            "renewal": {"type": "string", "description": "Automatic renewal terms"},
        },
    }
    response = api.post(
        f"/api/v1/documents/{doc_id}/extract", headers=login(api, owner), json={"schema": schema}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["data"]["supplier"] == "Example Industrial Ltd" and body["data"]["renewal"] is None
    assert [c["field"] for c in body["citations"]] == ["supplier"] and body[
        "invalid_citations_removed"
    ] == 1
    sent = next(r for r in llm_of(api).requests if r.purpose == "extract")
    data_schema = sent.json_schema["properties"]["data"]  # type: ignore[index]
    assert data_schema["additionalProperties"] is False and data_schema["properties"]["renewal"][
        "type"
    ] == ["string", "null"]


def test_extract_rejects_bad_schemas(api: TestClient, doc: tuple[str, SeedUser, SeedUser]) -> None:
    doc_id, owner, _ = doc
    url = f"/api/v1/documents/{doc_id}/extract"
    headers = login(api, owner)
    assert api.post(url, headers=headers, json={"schema": {"type": "string"}}).status_code == 422
    assert (
        api.post(
            url,
            headers=headers,
            json={"schema": {"type": "object", "properties": {"x": {"type": "blob"}}}},
        ).status_code
        == 422
    )


def test_intelligence_requires_read_access(
    api: TestClient, doc: tuple[str, SeedUser, SeedUser]
) -> None:
    doc_id, _, outsider = doc
    headers = login(api, outsider)
    assert (
        api.post(f"/api/v1/documents/{doc_id}/summarize", headers=headers, json={}).status_code
        == 404
    )
    schema = {"type": "object", "properties": {"x": {"type": "string"}}}
    assert (
        api.post(
            f"/api/v1/documents/{doc_id}/extract", headers=headers, json={"schema": schema}
        ).status_code
        == 404
    )
    assert (
        api.post(
            f"/api/v1/documents/{uuid.uuid4()}/summarize", headers=headers, json={}
        ).status_code
        == 404
    )
