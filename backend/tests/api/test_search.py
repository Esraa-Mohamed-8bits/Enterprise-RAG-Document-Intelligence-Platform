"""Search API: relevance plumbing, strategies, filters and - above all - isolation."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, replace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.api.conftest import DbHelper, SeedUser, index_of, login, run_jobs

TRAVEL = (
    "# Travel Policy\n\n## Hotels\n\nThe nightly hotel limit is 150 EUR in most cities and 220 EUR in "
    "London, Paris and New York.\n\n## Flights\n\nEconomy class is mandatory for flights under six hours."
)
SALARIES = "# Compensation\n\nExecutive salary bands start at 250000 EUR per year for directors."
FOREIGN = (
    "# Other company\n\nThe nightly hotel limit is 999 EUR in London for this other organisation."
)


@dataclass
class World:
    org: uuid.UUID
    ws: uuid.UUID
    other_ws: uuid.UUID
    editor: SeedUser
    viewer: SeedUser
    outsider: SeedUser
    stranger: SeedUser
    travel_id: str
    salaries_id: str


def _upload(
    api: TestClient, user: SeedUser, ws: uuid.UUID, name: str, text: str, **form: str
) -> str:
    response = api.post(
        f"/api/v1/workspaces/{ws}/documents",
        headers=login(api, user),
        files={"file": (name, text.encode())},
        data=form,
    )
    assert response.status_code == 202, response.text
    return str(response.json()["id"])


@pytest.fixture
def w(api: TestClient, db: DbHelper) -> World:
    org = db.org()
    ws, other_ws = db.workspace(org, "Ops"), db.workspace(org, "HR")
    editor, viewer, outsider = db.user(org), db.user(org), db.user(org)
    db.member(ws, editor, "editor")
    db.member(ws, viewer, "viewer")
    db.member(other_ws, editor, "editor")
    db.member(other_ws, outsider, "viewer")
    stranger_org = db.org()
    stranger = db.user(stranger_org)
    stranger_ws = db.workspace(stranger_org, "Theirs")
    db.member(stranger_ws, stranger, "editor")

    travel = _upload(api, editor, ws, "travel.md", TRAVEL, tags="travel")
    salaries = _upload(api, editor, ws, "salaries.md", SALARIES, acl_mode="restricted")
    _upload(api, editor, other_ws, "hr.md", "# HR\n\nThe hotel limit for HR offsites is 180 EUR.")
    _upload(api, stranger, stranger_ws, "foreign.md", FOREIGN)
    run_jobs(api)
    return World(org, ws, other_ws, editor, viewer, outsider, stranger, travel, salaries)


def _search(api: TestClient, user: SeedUser, query: str, **body: object) -> Any:
    response = api.post("/api/v1/search", headers=login(api, user), json={"query": query, **body})
    assert response.status_code == 200, response.text
    return response.json()


def _docs(result: Any) -> set[str]:
    return {hit["document_id"] for hit in result["results"]}


def test_search_finds_relevant_chunk_with_provenance(api: TestClient, w: World) -> None:
    result = _search(api, w.viewer, "hotel limit London", workspace_ids=[str(w.ws)])
    top = result["results"][0]
    assert top["document_id"] == w.travel_id and "220 EUR" in top["excerpt"]
    assert (
        top["section_path"] == ["Travel Policy", "Hotels"] and top["document_title"] == "travel.md"
    )
    assert top["scores"]["rerank"] is not None and top["scores"]["fused"] > 0
    assert result["sufficient"] is True and set(result["timings_ms"]) >= {
        "search",
        "hydrate",
        "rerank",
        "total",
    }


@pytest.mark.parametrize("strategy", ["dense", "bm25", "hybrid"])
def test_each_strategy_returns_results(api: TestClient, w: World, strategy: str) -> None:
    result = _search(
        api, w.viewer, "economy class flights", options={"strategy": strategy, "rerank": False}
    )
    assert w.travel_id in _docs(result)


def test_viewer_never_sees_other_workspaces_orgs_or_restricted_docs(
    api: TestClient, w: World
) -> None:
    for query in ["hotel limit London", "executive salary bands directors", "HR offsites hotel"]:
        docs = _docs(_search(api, w.viewer, query))
        assert docs <= {w.travel_id}, query  # only the workspace-visible doc of their workspace
    # Asking for a workspace they do not belong to only narrows to nothing.
    narrowed = _search(api, w.viewer, "hotel limit", workspace_ids=[str(w.other_ws)])
    assert narrowed["results"] == [] and narrowed["reason"] == "no_accessible_documents"
    # Filtering by a restricted document id they cannot read yields nothing.
    leak = _search(api, w.viewer, "salary bands", filters={"document_ids": [w.salaries_id]})
    assert leak["results"] == []


def test_other_organisations_are_invisible(api: TestClient, w: World) -> None:
    result = _search(api, w.stranger, "hotel limit London")
    assert all("999 EUR" in h["excerpt"] for h in result["results"])
    assert w.travel_id not in _docs(result)
    assert w.travel_id not in _docs(
        _search(api, w.stranger, "hotel limit", workspace_ids=[str(w.ws)])
    )


def test_restricted_document_requires_grant(api: TestClient, w: World) -> None:
    assert w.salaries_id in _docs(_search(api, w.editor, "executive salary bands"))  # uploader
    assert w.salaries_id not in _docs(_search(api, w.viewer, "executive salary bands"))
    grant = api.put(
        f"/api/v1/documents/{w.salaries_id}/permissions/{w.viewer.id}",
        headers=login(api, w.editor),
        json={"permission": "read"},
    )
    assert grant.status_code == 200
    assert w.salaries_id in _docs(_search(api, w.viewer, "executive salary bands"))


def test_hydration_blocks_chunks_the_index_wrongly_returns(api: TestClient, w: World) -> None:
    """Simulate index/ACL drift: the index claims the restricted doc is public."""
    index = index_of(api)
    for pid, (chunk, dense, sparse) in list(index.points.items()):
        if str(chunk.document_id) == w.salaries_id:
            index.points[pid] = (replace(chunk, restricted=False), dense, sparse)
    result = _search(api, w.viewer, "executive salary bands", options={"rerank": False})
    assert w.salaries_id not in _docs(result)  # PostgreSQL re-check still refuses it


def test_removed_member_loses_search_access_immediately(
    api: TestClient, w: World, db: DbHelper
) -> None:
    assert _docs(_search(api, w.viewer, "hotel limit")) == {w.travel_id}
    db.sql("DELETE FROM workspace_memberships WHERE user_id = $1", w.viewer.id)
    result = _search(api, w.viewer, "hotel limit")
    assert result["results"] == [] and result["reason"] == "no_accessible_documents"


def test_filters_narrow_results(api: TestClient, w: World) -> None:
    tagged = _search(api, w.editor, "hotel limit", filters={"tags": ["TRAVEL"]})
    assert _docs(tagged) == {w.travel_id}
    assert _search(api, w.editor, "hotel limit", filters={"tags": ["nope"]})["results"] == []


def test_deleted_documents_disappear_from_search(api: TestClient, w: World) -> None:
    assert (
        api.delete(f"/api/v1/documents/{w.travel_id}", headers=login(api, w.editor)).status_code
        == 202
    )
    assert w.travel_id not in _docs(
        _search(api, w.viewer, "hotel limit London")
    )  # before the purge runs


def test_no_match_is_reported_as_insufficient(api: TestClient, w: World) -> None:
    result = _search(api, w.viewer, "quantum chromodynamics lattice", options={"strategy": "bm25"})
    assert (
        result["results"] == []
        and result["sufficient"] is False
        and result["reason"] == "no_results"
    )


def test_search_history_and_validation(api: TestClient, w: World) -> None:
    _search(api, w.viewer, "hotel limit London")
    history = api.get("/api/v1/search/history", headers=login(api, w.viewer)).json()
    assert history[0]["query"] == "hotel limit London" and history[0]["result_count"] >= 1
    headers = login(api, w.viewer)
    assert api.post("/api/v1/search", headers=headers, json={"query": ""}).status_code == 422
    assert (
        api.post("/api/v1/search", headers=headers, json={"query": "x" * 1001}).status_code == 422
    )
    assert (
        api.post(
            "/api/v1/search", headers=headers, json={"query": "x", "options": {"top_k": 999}}
        ).status_code
        == 422
    )
    assert api.post("/api/v1/search", json={"query": "x"}).status_code == 401
