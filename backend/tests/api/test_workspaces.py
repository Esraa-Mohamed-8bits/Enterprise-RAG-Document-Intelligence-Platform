from __future__ import annotations

import uuid
from dataclasses import dataclass

import pytest
from fastapi.testclient import TestClient

from tests.api.conftest import DbHelper, SeedUser, login

WS = "/api/v1/workspaces"


@dataclass
class World:
    org_id: uuid.UUID
    ws: uuid.UUID
    org_admin: SeedUser  # org admin, NOT a member of ws
    ws_admin: SeedUser
    editor: SeedUser
    viewer: SeedUser
    outsider: SeedUser  # same org, not a member
    stranger: SeedUser  # another org


@pytest.fixture
def world(db: DbHelper) -> World:
    org = db.org()
    ws = db.workspace(org, "Legal")
    w = World(
        org_id=org,
        ws=ws,
        org_admin=db.user(org, role="admin"),
        ws_admin=db.user(org),
        editor=db.user(org),
        viewer=db.user(org),
        outsider=db.user(org),
        stranger=db.user(db.org(), role="owner"),
    )
    db.member(ws, w.ws_admin, "admin")
    db.member(ws, w.editor, "editor")
    db.member(ws, w.viewer, "viewer")
    return w


def test_org_admin_creates_workspace_and_becomes_admin(
    api: TestClient, db: DbHelper, world: World
) -> None:
    headers = login(api, world.org_admin)
    response = api.post(
        WS, headers=headers, json={"name": "  Finance  ", "description": "Quarterly reports"}
    )
    assert response.status_code == 201
    body = response.json()
    assert body["name"] == "Finance" and body["my_role"] == "admin"
    assert sorted(body["permissions"]) == ["manage", "read", "write"]
    assert api.post(WS, headers=headers, json={"name": "Finance"}).status_code == 409
    assert api.post(WS, headers=headers, json={"name": ""}).status_code == 422
    assert "workspace.create" in db.audit_actions(world.org_id)


def test_workspace_listing_respects_membership(api: TestClient, db: DbHelper, world: World) -> None:
    other_ws = db.workspace(world.org_id, "HR")
    db.workspace(db.org(), "Foreign")  # another org: never listed

    viewer_list = api.get(WS, headers=login(api, world.viewer)).json()
    assert [w["name"] for w in viewer_list] == ["Legal"]
    assert viewer_list[0]["permissions"] == ["read"]

    assert api.get(WS, headers=login(api, world.outsider)).json() == []

    admin_list = api.get(WS, headers=login(api, world.org_admin)).json()
    assert {w["name"] for w in admin_list} == {"Legal", "HR"}
    assert all(w["my_role"] is None and w["permissions"] == ["manage"] for w in admin_list)
    assert str(other_ws) in {w["id"] for w in admin_list}


def test_non_members_get_404_not_403(api: TestClient, world: World) -> None:
    for user in (world.outsider, world.stranger):
        headers = login(api, user)
        for method, path in [
            ("GET", f"{WS}/{world.ws}"),
            ("PATCH", f"{WS}/{world.ws}"),
            ("DELETE", f"{WS}/{world.ws}"),
            ("GET", f"{WS}/{world.ws}/members"),
            ("GET", f"{WS}/{world.ws}/collections"),
            ("POST", f"{WS}/{world.ws}/collections"),
        ]:
            response = api.request(method, path, headers=headers, json={"name": "x"})
            assert response.status_code == 404, (user.email, method, path, response.text)


def test_unknown_and_malformed_ids(api: TestClient, world: World) -> None:
    headers = login(api, world.viewer)
    assert api.get(f"{WS}/{uuid.uuid4()}", headers=headers).status_code == 404
    assert api.get(f"{WS}/not-a-uuid", headers=headers).status_code == 422


def test_org_admin_manages_but_cannot_read_content(api: TestClient, world: World) -> None:
    headers = login(api, world.org_admin)
    detail = api.get(f"{WS}/{world.ws}", headers=headers)
    assert detail.status_code == 200 and detail.json()["permissions"] == ["manage"]
    assert api.get(f"{WS}/{world.ws}/members", headers=headers).status_code == 200
    # Managing a workspace does not grant read access to its content.
    assert api.get(f"{WS}/{world.ws}/collections", headers=headers).status_code == 403
    assert (
        api.post(f"{WS}/{world.ws}/collections", headers=headers, json={"name": "x"}).status_code
        == 403
    )


def test_collection_permissions_by_role(api: TestClient, db: DbHelper, world: World) -> None:
    url = f"{WS}/{world.ws}/collections"
    viewer, editor, admin = (login(api, u) for u in (world.viewer, world.editor, world.ws_admin))

    assert api.post(url, headers=viewer, json={"name": "Contracts"}).status_code == 403
    created = api.post(url, headers=editor, json={"name": "Contracts", "description": "Signed"})
    assert created.status_code == 201
    cid = created.json()["id"]
    assert api.post(url, headers=editor, json={"name": "Contracts"}).status_code == 409

    assert [c["name"] for c in api.get(url, headers=viewer).json()] == ["Contracts"]
    renamed = api.patch(f"{url}/{cid}", headers=editor, json={"name": "Agreements"})
    assert renamed.status_code == 200 and renamed.json()["name"] == "Agreements"
    assert api.patch(f"{url}/{cid}", headers=viewer, json={"name": "x"}).status_code == 403

    assert api.delete(f"{url}/{cid}", headers=editor).status_code == 403
    assert api.delete(f"{url}/{cid}", headers=admin).status_code == 204
    assert api.delete(f"{url}/{cid}", headers=admin).status_code == 404
    actions = db.audit_actions(world.org_id)
    assert {"collection.create", "collection.update", "collection.delete"} <= set(actions)


def test_collection_from_other_workspace_is_not_reachable(
    api: TestClient, db: DbHelper, world: World
) -> None:
    other_ws = db.workspace(world.org_id, "Other")
    db.member(other_ws, world.editor, "editor")
    headers = login(api, world.editor)
    cid = api.post(f"{WS}/{other_ws}/collections", headers=headers, json={"name": "Secret"}).json()[
        "id"
    ]
    # Addressing the collection through a workspace it does not belong to fails.
    assert (
        api.patch(
            f"{WS}/{world.ws}/collections/{cid}", headers=headers, json={"name": "x"}
        ).status_code
        == 404
    )


def test_member_management(api: TestClient, db: DbHelper, world: World) -> None:
    url = f"{WS}/{world.ws}/members"
    admin = login(api, world.ws_admin)

    assert (
        api.post(
            url,
            headers=login(api, world.editor),
            json={"user_id": str(world.outsider.id), "role": "viewer"},
        ).status_code
        == 403
    )

    added = api.post(url, headers=admin, json={"user_id": str(world.outsider.id), "role": "viewer"})
    assert added.status_code == 201 and added.json()["role"] == "viewer"
    assert (
        api.post(
            url, headers=admin, json={"user_id": str(world.outsider.id), "role": "viewer"}
        ).status_code
        == 409
    )

    # Users from another org, unknown users and inactive users cannot be added.
    assert (
        api.post(
            url, headers=admin, json={"user_id": str(world.stranger.id), "role": "viewer"}
        ).status_code
        == 404
    )
    assert (
        api.post(
            url, headers=admin, json={"user_id": str(uuid.uuid4()), "role": "viewer"}
        ).status_code
        == 404
    )
    inactive = db.user(world.org_id, active=False)
    assert (
        api.post(
            url, headers=admin, json={"user_id": str(inactive.id), "role": "viewer"}
        ).status_code
        == 404
    )

    promoted = api.patch(f"{url}/{world.outsider.id}", headers=admin, json={"role": "editor"})
    assert promoted.status_code == 200 and promoted.json()["role"] == "editor"
    members = {m["email"]: m["role"] for m in api.get(url, headers=login(api, world.viewer)).json()}
    assert members[world.outsider.email] == "editor"

    assert api.delete(f"{url}/{world.outsider.id}", headers=admin).status_code == 204
    assert api.delete(f"{url}/{world.outsider.id}", headers=admin).status_code == 404
    assert {"membership.add", "membership.update", "membership.remove"} <= set(
        db.audit_actions(world.org_id)
    )


def test_removed_member_loses_access_immediately(api: TestClient, world: World) -> None:
    viewer = login(api, world.viewer)
    assert api.get(f"{WS}/{world.ws}/collections", headers=viewer).status_code == 200
    admin = login(api, world.ws_admin)
    assert (
        api.delete(f"{WS}/{world.ws}/members/{world.viewer.id}", headers=admin).status_code == 204
    )
    assert api.get(f"{WS}/{world.ws}/collections", headers=viewer).status_code == 404


def test_last_workspace_admin_is_protected(api: TestClient, world: World) -> None:
    url = f"{WS}/{world.ws}/members/{world.ws_admin.id}"
    admin = login(api, world.ws_admin)
    assert api.patch(url, headers=admin, json={"role": "viewer"}).status_code == 409
    assert api.delete(url, headers=admin).status_code == 409
    # With a second admin, demotion works.
    api.patch(f"{WS}/{world.ws}/members/{world.editor.id}", headers=admin, json={"role": "admin"})
    assert api.patch(url, headers=admin, json={"role": "viewer"}).status_code == 200


def test_org_admin_can_manage_members_without_membership(api: TestClient, world: World) -> None:
    headers = login(api, world.org_admin)
    url = f"{WS}/{world.ws}/members"
    assert (
        api.post(
            url, headers=headers, json={"user_id": str(world.outsider.id), "role": "viewer"}
        ).status_code
        == 201
    )


def test_archive_blocks_writes_until_unarchived(
    api: TestClient, db: DbHelper, world: World
) -> None:
    admin = login(api, world.ws_admin)
    archived = api.delete(f"{WS}/{world.ws}", headers=admin)
    assert archived.status_code == 200 and archived.json()["archived"] is True

    editor = login(api, world.editor)
    assert (
        api.post(f"{WS}/{world.ws}/collections", headers=editor, json={"name": "x"}).status_code
        == 409
    )
    assert (
        api.get(f"{WS}/{world.ws}/collections", headers=editor).status_code == 200
    )  # still readable
    assert api.get(WS, headers=editor).json() == []
    assert len(api.get(WS, headers=editor, params={"include_archived": True}).json()) == 1
    assert api.patch(f"{WS}/{world.ws}", headers=admin, json={"name": "Renamed"}).status_code == 409

    restored = api.patch(f"{WS}/{world.ws}", headers=admin, json={"archived": False})
    assert restored.status_code == 200 and restored.json()["archived"] is False
    assert (
        api.post(f"{WS}/{world.ws}/collections", headers=editor, json={"name": "x"}).status_code
        == 201
    )
    assert {"workspace.archive", "workspace.unarchive"} <= set(db.audit_actions(world.org_id))


def test_workspace_rename_by_admin_only(api: TestClient, world: World) -> None:
    assert (
        api.patch(
            f"{WS}/{world.ws}", headers=login(api, world.editor), json={"name": "X"}
        ).status_code
        == 403
    )
    renamed = api.patch(
        f"{WS}/{world.ws}", headers=login(api, world.ws_admin), json={"name": "Legal & Compliance"}
    )
    assert renamed.status_code == 200 and renamed.json()["name"] == "Legal & Compliance"


def test_me_lists_memberships(api: TestClient, world: World) -> None:
    me = api.get("/api/v1/auth/me", headers=login(api, world.editor)).json()
    assert me["workspaces"] == [{"id": str(world.ws), "name": "Legal", "role": "editor"}]


def test_api_rate_limit_headers(api: TestClient, world: World) -> None:
    response = api.get(WS, headers=login(api, world.viewer))
    assert response.headers["x-ratelimit-limit"] == "60"
    assert int(response.headers["x-ratelimit-remaining"]) == 59
