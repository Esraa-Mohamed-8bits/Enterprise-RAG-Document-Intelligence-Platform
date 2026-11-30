from __future__ import annotations

import uuid
from dataclasses import dataclass

import pytest
from fastapi.testclient import TestClient

from tests.api.conftest import DbHelper, SeedUser, index_of, login, run_jobs
from tests.docgen import docx_bytes, docx_zip_bomb, text_pdf

TEXT = b"Quarterly revenue grew by 12 percent. The board approved the budget."


@dataclass
class World:
    org: uuid.UUID
    ws: uuid.UUID
    ws_admin: SeedUser
    editor: SeedUser
    editor2: SeedUser
    viewer: SeedUser
    org_admin: SeedUser  # not a member
    outsider: SeedUser  # same org, not a member
    stranger: SeedUser  # other org


@pytest.fixture
def w(db: DbHelper) -> World:
    org = db.org()
    ws = db.workspace(org, "Finance")
    world = World(
        org,
        ws,
        db.user(org),
        db.user(org),
        db.user(org),
        db.user(org),
        db.user(org, role="admin"),
        db.user(org),
        db.user(db.org(), role="owner"),
    )
    db.member(ws, world.ws_admin, "admin")
    db.member(ws, world.editor, "editor")
    db.member(ws, world.editor2, "editor")
    db.member(ws, world.viewer, "viewer")
    return world


def _upload(
    api: TestClient,
    user: SeedUser,
    ws: uuid.UUID,
    name: str = "report.txt",
    data: bytes = TEXT,
    **form: str,
) -> object:
    return api.post(
        f"/api/v1/workspaces/{ws}/documents",
        headers=login(api, user),
        files={"file": (name, data)},
        data=form,
    )


def test_upload_response_and_queue(api: TestClient, db: DbHelper, w: World) -> None:
    response = _upload(api, w.editor, w.ws, "Q3 report.txt", title="  Q3 results ", tags="Finance")
    assert response.status_code == 202  # type: ignore[attr-defined]
    body = response.json()  # type: ignore[attr-defined]
    assert body["title"] == "Q3 results" and body["original_filename"] == "Q3 report.txt"
    assert body["mime_type"] == "text/plain" and body["size_bytes"] == len(TEXT)
    assert body["tags"] == ["finance"] and body["acl_mode"] == "workspace"
    assert api.app.state.task_queue.ingest  # type: ignore[attr-defined]
    assert "document.upload" in db.audit_actions(w.org)
    stored = db.sql("SELECT storage_key, sha256 FROM documents")[0]
    assert stored["storage_key"] == f"{w.org}/{body['id']}/original"  # never the user's filename


@pytest.mark.parametrize(
    ("name", "data", "status", "code"),
    [
        ("virus.exe", b"MZ...", 415, "unsupported_type"),
        ("fake.pdf", b"not a pdf", 415, "unsupported_type"),
        ("empty.txt", b"", 422, "corrupt_file"),
        ("binary.txt", b"\x00\x01\x02", 422, "corrupt_file"),
    ],
)
def test_upload_rejections(
    api: TestClient, w: World, name: str, data: bytes, status: int, code: str
) -> None:
    response = _upload(api, w.editor, w.ws, name, data)
    assert response.status_code == status, response.text  # type: ignore[attr-defined]
    assert response.json()["error"]["details"]["error_code"] == code  # type: ignore[attr-defined]
    assert api.app.state.task_queue.ingest == []  # type: ignore[attr-defined]


def test_zip_bomb_rejected(api: TestClient, w: World) -> None:
    response = _upload(api, w.editor, w.ws, "bomb.docx", docx_zip_bomb(250))
    assert response.status_code == 422  # type: ignore[attr-defined]
    assert response.json()["error"]["details"]["error_code"] == "archive_too_large"  # type: ignore[attr-defined]


def test_oversized_upload_rejected_before_reading(api: TestClient, w: World) -> None:
    limit = api.app.state.settings.max_upload_bytes  # type: ignore[attr-defined]
    response = api.post(
        f"/api/v1/workspaces/{w.ws}/documents",
        headers={**login(api, w.editor), "Content-Length": str(limit + 5 * 1024 * 1024)},
        content=b"x" * 10,
    )
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "payload_too_large"


def test_large_json_bodies_rejected(api: TestClient, w: World) -> None:
    response = api.post(
        "/api/v1/auth/login", json={"email": "a@acme.example.com", "password": "x" * 2_000_000}
    )
    assert response.status_code == 413


def test_duplicate_detection(api: TestClient, w: World, db: DbHelper) -> None:
    first = _upload(api, w.editor, w.ws).json()  # type: ignore[attr-defined]
    again = _upload(api, w.editor2, w.ws, "renamed.txt")
    assert again.status_code == 409  # type: ignore[attr-defined]
    assert again.json()["error"]["details"]["duplicate_of"] == first["id"]  # type: ignore[attr-defined]
    other_ws = db.workspace(w.org, "Other")
    db.member(other_ws, w.editor, "editor")
    assert _upload(api, w.editor, other_ws).status_code == 202  # type: ignore[attr-defined]


def test_upload_permissions(api: TestClient, w: World) -> None:
    assert _upload(api, w.viewer, w.ws).status_code == 403  # type: ignore[attr-defined]
    assert _upload(api, w.outsider, w.ws).status_code == 404  # type: ignore[attr-defined]
    assert _upload(api, w.stranger, w.ws).status_code == 404  # type: ignore[attr-defined]
    bad_collection = _upload(api, w.editor, w.ws, collection_id=str(uuid.uuid4()))
    assert bad_collection.status_code == 422  # type: ignore[attr-defined]


def test_restricted_document_visibility(api: TestClient, w: World) -> None:
    created = _upload(api, w.editor, w.ws, acl_mode="restricted").json()  # type: ignore[attr-defined]
    run_jobs(api)
    url = f"/api/v1/documents/{created['id']}"

    def status(user: SeedUser, path: str = "") -> int:
        return api.get(url + path, headers=login(api, user)).status_code

    # Uploader (auto-granted write) sees and reads it.
    assert status(w.editor) == 200 and status(w.editor, "/content") == 200
    assert sorted(api.get(url, headers=login(api, w.editor)).json()["permissions"]) == [
        "manage_acl",
        "read",
        "view",
        "write",
    ]
    # Other members do not even see it.
    for user in (w.viewer, w.editor2, w.outsider, w.stranger):
        assert status(user) == 404, user.email
    listed = api.get(f"/api/v1/workspaces/{w.ws}/documents", headers=login(api, w.viewer)).json()[
        "items"
    ]
    assert listed == []
    # Workspace admins and org admins see metadata (to manage it) but cannot read content.
    for manager in (w.ws_admin, w.org_admin):
        assert status(manager) == 200
        assert status(manager, "/content") == 403
        assert status(manager, "/download") == 403
        assert status(manager, "/permissions") == 200

    # Grant the viewer read access.
    grant = api.put(
        f"{url}/permissions/{w.viewer.id}",
        headers=login(api, w.editor),
        json={"permission": "read"},
    )
    assert grant.status_code == 200
    assert status(w.viewer, "/content") == 200
    assert api.patch(url, headers=login(api, w.viewer), json={"title": "x"}).status_code == 403
    # Revocation is immediate.
    assert (
        api.delete(f"{url}/permissions/{w.viewer.id}", headers=login(api, w.editor)).status_code
        == 204
    )
    assert status(w.viewer) == 404


def test_grants_require_workspace_membership(api: TestClient, w: World) -> None:
    created = _upload(api, w.editor, w.ws, acl_mode="restricted").json()  # type: ignore[attr-defined]
    url = f"/api/v1/documents/{created['id']}/permissions"
    headers = login(api, w.editor)
    assert (
        api.put(f"{url}/{w.outsider.id}", headers=headers, json={"permission": "read"}).status_code
        == 422
    )
    assert (
        api.put(f"{url}/{w.stranger.id}", headers=headers, json={"permission": "read"}).status_code
        == 404
    )
    assert (
        api.put(
            f"{url}/{w.viewer.id}", headers=login(api, w.viewer), json={"permission": "read"}
        ).status_code
        == 404
    )


def test_update_propagates_to_index(api: TestClient, w: World, db: DbHelper) -> None:
    created = _upload(api, w.editor, w.ws).json()  # type: ignore[attr-defined]
    run_jobs(api)
    url = f"/api/v1/documents/{created['id']}"
    collection = api.post(
        f"/api/v1/workspaces/{w.ws}/collections",
        headers=login(api, w.editor),
        json={"name": "Reports"},
    ).json()["id"]

    updated = api.patch(
        url,
        headers=login(api, w.editor),
        json={"title": "Renamed", "tags": ["Q3", "Board"], "collection_id": collection},
    )
    assert updated.status_code == 200
    body = updated.json()
    assert (
        body["title"] == "Renamed"
        and body["tags"] == ["board", "q3"]
        and body["collection_id"] == collection
    )
    chunks = [c for c, _, _ in index_of(api).points.values()]
    assert chunks and all(
        c.tags == ("board", "q3") and str(c.collection_id) == collection for c in chunks
    )

    restricted = api.patch(url, headers=login(api, w.editor), json={"acl_mode": "restricted"})
    assert restricted.status_code == 200
    assert all(c.restricted for c, _, _ in index_of(api).points.values())
    cleared = api.patch(url, headers=login(api, w.editor), json={"collection_id": None})
    assert cleared.json()["collection_id"] is None

    assert api.patch(url, headers=login(api, w.editor), json={}).status_code == 422
    assert api.patch(url, headers=login(api, w.editor), json={"acl_mode": None}).status_code == 422
    assert "document.update" in db.audit_actions(w.org)


def test_viewer_cannot_change_documents(api: TestClient, w: World) -> None:
    created = _upload(api, w.editor, w.ws).json()  # type: ignore[attr-defined]
    url = f"/api/v1/documents/{created['id']}"
    viewer = login(api, w.viewer)
    assert api.get(url, headers=viewer).status_code == 200
    assert api.patch(url, headers=viewer, json={"title": "x"}).status_code == 403
    assert api.delete(url, headers=viewer).status_code == 403
    assert api.post(f"{url}/reindex", headers=viewer).status_code == 403
    assert api.patch(url, headers=viewer, json={"acl_mode": "restricted"}).status_code == 403


def test_listing_filters_and_pagination(api: TestClient, w: World) -> None:
    for i in range(5):
        _upload(
            api,
            w.editor,
            w.ws,
            f"doc{i}.txt",
            f"Document number {i} text.".encode(),
            tags="even" if i % 2 == 0 else "odd",
        )
    _upload(api, w.editor, w.ws, "readme.md", b"# Notes\n\nSome notes.")
    headers = login(api, w.viewer)
    url = f"/api/v1/workspaces/{w.ws}/documents"

    seen, cursor = [], None
    while True:
        params: dict[str, str | int] = {"limit": 4}
        if cursor:
            params["cursor"] = cursor
        page = api.get(url, headers=headers, params=params).json()
        seen += [d["original_filename"] for d in page["items"]]
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert len(seen) == 6 and len(set(seen)) == 6
    assert len(api.get(url, headers=headers, params={"tag": "EVEN"}).json()["items"]) == 3
    assert [
        d["original_filename"]
        for d in api.get(url, headers=headers, params={"mime_type": "text/markdown"}).json()[
            "items"
        ]
    ] == ["readme.md"]
    assert [
        d["original_filename"]
        for d in api.get(url, headers=headers, params={"q": "doc3"}).json()["items"]
    ] == ["doc3.txt"]
    assert len(api.get(url, headers=headers, params={"status": "queued"}).json()["items"]) == 6


def test_download(api: TestClient, w: World) -> None:
    pdf = text_pdf(["Hello"])
    created = _upload(api, w.editor, w.ws, 'Q3 "final".pdf', pdf).json()  # type: ignore[attr-defined]
    response = api.get(f"/api/v1/documents/{created['id']}/download", headers=login(api, w.viewer))
    assert response.status_code == 200
    assert response.content == pdf
    assert response.headers["content-type"] == "application/octet-stream"
    assert response.headers["content-disposition"].startswith("attachment;")
    assert response.headers["cache-control"] == "private, no-store"
    assert (
        api.get(
            f"/api/v1/documents/{created['id']}/download", headers=login(api, w.outsider)
        ).status_code
        == 404
    )


def test_delete_flow(api: TestClient, w: World, db: DbHelper) -> None:
    created = _upload(api, w.editor, w.ws).json()  # type: ignore[attr-defined]
    url = f"/api/v1/documents/{created['id']}"
    assert api.delete(url, headers=login(api, w.editor)).status_code == 202
    assert api.get(url, headers=login(api, w.editor)).status_code == 404
    assert api.delete(url, headers=login(api, w.editor)).status_code == 404
    assert (
        api.get(f"/api/v1/workspaces/{w.ws}/documents", headers=login(api, w.editor)).json()[
            "items"
        ]
        == []
    )
    assert "document.delete" in db.audit_actions(w.org)


def test_docx_upload_end_to_end(api: TestClient, w: World) -> None:
    data = docx_bytes(
        [("h1", "Benefits"), ("p", "Employees receive 25 days of paid leave per year.")]
    )
    created = _upload(api, w.editor, w.ws, "handbook.docx", data).json()  # type: ignore[attr-defined]
    run_jobs(api)
    content = api.get(
        f"/api/v1/documents/{created['id']}/content", headers=login(api, w.viewer)
    ).json()
    assert content["version"] == 1
    assert any(
        c["section_path"] == ["Benefits"] and "25 days" in c["text"] for c in content["chunks"]
    )


def test_processing_events_stream(api: TestClient, w: World) -> None:
    created = _upload(api, w.editor, w.ws).json()  # type: ignore[attr-defined]
    run_jobs(api)
    with api.stream(
        "GET", f"/api/v1/documents/{created['id']}/events", headers=login(api, w.viewer)
    ) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        body = "".join(response.iter_text())
    assert (
        "event: status" in body
        and '"status": "indexed"' in body
        and body.rstrip().endswith("data: {}")
    )
    assert (
        api.get(
            f"/api/v1/documents/{created['id']}/events", headers=login(api, w.outsider)
        ).status_code
        == 404
    )
