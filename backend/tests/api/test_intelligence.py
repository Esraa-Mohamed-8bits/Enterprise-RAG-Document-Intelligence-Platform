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


@pytest.fixture
def two_versions(api: TestClient, db: DbHelper) -> tuple[str, str, SeedUser, SeedUser]:
    org = db.org()
    owner, outsider = db.user(org), db.user(org)
    ws = db.workspace(org, "Policies")
    db.member(ws, owner, "editor")
    old = "# Remote Work Policy 2022\n\nEmployees may work remotely up to 2 days per week.\n\nEquipment is provided on request."
    new = "# Remote Work Policy 2024\n\nEmployees may work remotely up to 3 days per week.\n\nA home office allowance of 300 EUR is paid yearly."
    ids = []
    for name, text in (("remote-2022.md", old), ("remote-2024.md", new)):
        r = api.post(
            f"/api/v1/workspaces/{ws}/documents",
            headers=login(api, owner),
            files={"file": (name, text.encode())},
        )
        ids.append(r.json()["id"])
    run_jobs(api)
    return ids[0], ids[1], owner, outsider


def test_compare_cites_both_documents(
    api: TestClient, two_versions: tuple[str, str, SeedUser, SeedUser]
) -> None:
    a, b, owner, _ = two_versions
    llm_of(api).script(
        "compare",
        json.dumps(
            {
                "summary": "The 2024 policy allows more remote days [S1][S2] and adds an allowance [S9].",
                "differences": [
                    {
                        "aspect": "remote days",
                        "change": "changed",
                        "description": "2 days [S1] became 3 days [S2].",
                    },
                    {
                        "aspect": "allowance",
                        "change": "only_in_b",
                        "description": "A 300 EUR allowance is new [S2][S5].",
                    },
                    {
                        "aspect": "invented",
                        "change": "changed",
                        "description": "Unsupported claim without sources.",
                    },
                ],
            }
        ),
    )
    response = api.post(
        "/api/v1/documents/compare",
        headers=login(api, owner),
        json={"document_ids": [a, b], "aspects": ["remote days"]},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["document_a"]["id"] == a and body["document_b"]["id"] == b
    assert [d["aspect"] for d in body["differences"]] == [
        "remote days",
        "allowance",
    ]  # uncited item dropped
    first = body["differences"][0]
    assert {c["document"] for c in first["citations"]} == {"a", "b"}
    assert (
        "[S9]" not in body["summary_markdown"] and body["unsupported_items_removed"] == 3
    )  # S9, S5, uncited item
    request = next(r for r in llm_of(api).requests if r.purpose == "compare")
    content = request.messages[0].content
    assert (
        'document="Document A: remote-2022.md"' in content
        and 'document="Document B: remote-2024.md"' in content
    )
    assert "Focus on these aspects: remote days" in content


def test_compare_validation_and_access(
    api: TestClient, two_versions: tuple[str, str, SeedUser, SeedUser]
) -> None:
    a, b, owner, outsider = two_versions
    headers = login(api, owner)
    assert (
        api.post(
            "/api/v1/documents/compare", headers=headers, json={"document_ids": [a, a]}
        ).status_code
        == 422
    )
    assert (
        api.post(
            "/api/v1/documents/compare", headers=headers, json={"document_ids": [a]}
        ).status_code
        == 422
    )
    assert (
        api.post(
            "/api/v1/documents/compare", headers=login(api, outsider), json={"document_ids": [a, b]}
        ).status_code
        == 404
    )


def test_generated_questions_need_verbatim_evidence(
    api: TestClient, doc: tuple[str, SeedUser, SeedUser]
) -> None:
    doc_id, owner, outsider = doc
    chunks = api.get(f"/api/v1/documents/{doc_id}/content", headers=login(api, owner)).json()[
        "chunks"
    ]
    fee = next(
        f"S{c['chunk_index'] + 1}" for c in chunks if "monthly fee" in c["text"]
    )  # all chunks are sampled
    llm_of(api).script(
        "questions",
        json.dumps(
            {
                "questions": [
                    {
                        "question": "What is the monthly fee?",
                        "answer": "4250 EUR",
                        "source": fee,
                        "quote": "The monthly fee is 4250 EUR payable within 30 days.",
                    },
                    {
                        "question": "Who pays?",
                        "answer": "Acme",
                        "source": fee,
                        "quote": "Acme pays everything upfront.",
                    },
                    {"question": "Unknown source?", "answer": "x", "source": "S99", "quote": "x"},
                ]
            }
        ),
    )
    body = api.post(
        f"/api/v1/documents/{doc_id}/questions", headers=login(api, owner), json={"count": 5}
    ).json()
    assert body["review_required"] is True and body["rejected"] == 2
    [question] = body["questions"]
    assert question["question"] == "What is the monthly fee?" and question["source"]["chunk_id"]
    assert (
        api.post(
            f"/api/v1/documents/{doc_id}/questions", headers=login(api, owner), json={"count": 50}
        ).status_code
        == 422
    )
    assert (
        api.post(
            f"/api/v1/documents/{doc_id}/questions", headers=login(api, outsider), json={}
        ).status_code
        == 404
    )
