from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

from tests.api.conftest import DEFAULT_PASSWORD, DbHelper, SeedUser, login

USERS = "/api/v1/org/users"


@pytest.fixture
def org(db: DbHelper) -> dict[str, SeedUser]:
    org_id = db.org()
    return {
        "owner": db.user(org_id, role="owner", email="owner@acme.example.com"),
        "admin": db.user(org_id, role="admin", email="admin@acme.example.com"),
        "member": db.user(org_id, role="member", email="member@acme.example.com"),
    }


def _new_user(email: str = "new@acme.example.com", role: str = "member") -> dict[str, str]:
    return {
        "email": email,
        "full_name": "New Person",
        "password": DEFAULT_PASSWORD,
        "org_role": role,
    }


def test_get_org(api: TestClient, org: dict[str, SeedUser]) -> None:
    response = api.get("/api/v1/org", headers=login(api, org["member"]))
    assert response.status_code == 200
    assert response.json()["id"] == str(org["member"].org_id)


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", USERS, None),
        ("POST", USERS, _new_user()),
        ("GET", "/api/v1/org/audit-log", None),
        ("POST", "/api/v1/workspaces", {"name": "x"}),
    ],
)
def test_members_cannot_use_admin_endpoints(
    api: TestClient, org: dict[str, SeedUser], method: str, path: str, body: object
) -> None:
    response = api.request(method, path, headers=login(api, org["member"]), json=body)
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden"


def test_admin_creates_member_who_can_log_in(
    api: TestClient, db: DbHelper, org: dict[str, SeedUser]
) -> None:
    response = api.post(USERS, headers=login(api, org["admin"]), json=_new_user())
    assert response.status_code == 201, response.text
    created = response.json()
    assert (
        created["org_role"] == "member"
        and "password" not in created
        and "password_hash" not in created
    )
    assert (
        api.post(
            "/api/v1/auth/login",
            json={"email": "new@acme.example.com", "password": DEFAULT_PASSWORD},
        ).status_code
        == 200
    )
    assert "user.create" in db.audit_actions(org["admin"].org_id)


def test_duplicate_email_conflicts_across_case(api: TestClient, org: dict[str, SeedUser]) -> None:
    headers = login(api, org["admin"])
    response = api.post(USERS, headers=headers, json=_new_user(email="MEMBER@acme.example.com"))
    assert response.status_code == 409


def test_weak_password_rejected_without_echo(api: TestClient, org: dict[str, SeedUser]) -> None:
    body = {**_new_user(), "password": "tiny-pw"}
    response = api.post(USERS, headers=login(api, org["admin"]), json=body)
    assert response.status_code == 422
    assert "tiny-pw" not in response.text
    email_based = {
        **_new_user(email="alexander.hamilton@acme.example.com"),
        "password": "alexander.hamilton",
    }
    assert api.post(USERS, headers=login(api, org["admin"]), json=email_based).status_code == 422


def test_only_owner_grants_admin_roles(api: TestClient, org: dict[str, SeedUser]) -> None:
    admin_headers = login(api, org["admin"])
    assert api.post(USERS, headers=admin_headers, json=_new_user(role="admin")).status_code == 403
    assert api.post(USERS, headers=admin_headers, json=_new_user(role="owner")).status_code == 403
    member_id = org["member"].id
    assert (
        api.patch(
            f"{USERS}/{member_id}", headers=admin_headers, json={"org_role": "admin"}
        ).status_code
        == 403
    )

    owner_headers = login(api, org["owner"])
    assert api.post(USERS, headers=owner_headers, json=_new_user(role="admin")).status_code == 201
    promoted = api.patch(f"{USERS}/{member_id}", headers=owner_headers, json={"org_role": "admin"})
    assert promoted.status_code == 200 and promoted.json()["org_role"] == "admin"


def test_admin_cannot_modify_owner(api: TestClient, org: dict[str, SeedUser]) -> None:
    headers = login(api, org["admin"])
    owner_id = org["owner"].id
    assert (
        api.patch(f"{USERS}/{owner_id}", headers=headers, json={"is_active": False}).status_code
        == 403
    )
    assert (
        api.patch(f"{USERS}/{owner_id}", headers=headers, json={"org_role": "member"}).status_code
        == 403
    )


def test_cannot_change_own_role_or_deactivate_self(
    api: TestClient, org: dict[str, SeedUser]
) -> None:
    headers = login(api, org["owner"])
    me = org["owner"].id
    assert (
        api.patch(f"{USERS}/{me}", headers=headers, json={"org_role": "member"}).status_code == 403
    )
    assert api.delete(f"{USERS}/{me}", headers=headers).status_code == 403
    renamed = api.patch(f"{USERS}/{me}", headers=headers, json={"full_name": "Ada Lovelace"})
    assert renamed.status_code == 200 and renamed.json()["full_name"] == "Ada Lovelace"


def test_owner_can_demote_another_owner(
    api: TestClient, db: DbHelper, org: dict[str, SeedUser]
) -> None:
    second_owner = db.user(org["owner"].org_id, role="owner", email="owner2@acme.example.com")
    headers = login(api, second_owner)
    demoted = api.patch(f"{USERS}/{org['owner'].id}", headers=headers, json={"org_role": "admin"})
    assert demoted.status_code == 200
    # The demoted user is now an admin and can no longer touch owner accounts.
    assert (
        api.delete(f"{USERS}/{second_owner.id}", headers=login(api, org["owner"])).status_code
        == 403
    )


def test_deactivation_revokes_sessions(
    api: TestClient, db: DbHelper, org: dict[str, SeedUser]
) -> None:
    member_headers = login(api, org["member"])
    refresh_cookie = api.cookies["nexa_refresh"]
    admin_headers = login(api, org["admin"])
    response = api.delete(f"{USERS}/{org['member'].id}", headers=admin_headers)
    assert response.status_code == 200 and response.json()["is_active"] is False
    assert api.get("/api/v1/auth/me", headers=member_headers).status_code == 401
    api.cookies.clear()
    api.cookies.set("nexa_refresh", refresh_cookie, path="/api/v1/auth")
    assert api.post("/api/v1/auth/refresh").status_code == 401
    assert "user.deactivate" in db.audit_actions(org["admin"].org_id)


def test_cross_org_users_are_invisible(
    api: TestClient, db: DbHelper, org: dict[str, SeedUser]
) -> None:
    other = db.user(db.org(), email="stranger@other.example.com")
    headers = login(api, org["owner"])
    assert (
        api.patch(f"{USERS}/{other.id}", headers=headers, json={"full_name": "x"}).status_code
        == 404
    )
    assert api.delete(f"{USERS}/{other.id}", headers=headers).status_code == 404
    assert (
        api.patch(f"{USERS}/{uuid.uuid4()}", headers=headers, json={"full_name": "x"}).status_code
        == 404
    )
    listed = api.get(USERS, headers=headers).json()["items"]
    assert other.email not in {u["email"] for u in listed}
    directory = api.get("/api/v1/org/directory", headers=headers, params={"q": "stranger"}).json()
    assert directory == []


def test_user_list_pagination_and_filters(
    api: TestClient, db: DbHelper, org: dict[str, SeedUser]
) -> None:
    for i in range(5):
        db.user(org["owner"].org_id, email=f"bulk{i}@acme.example.com")
    db.user(org["owner"].org_id, email="gone@acme.example.com", active=False)
    headers = login(api, org["admin"])

    seen: list[str] = []
    cursor = None
    while True:
        params: dict[str, str | int] = {"limit": 3}
        if cursor:
            params["cursor"] = cursor
        page = api.get(USERS, headers=headers, params=params).json()
        seen += [u["email"] for u in page["items"]]
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert len(seen) == 8 and len(set(seen)) == 8 and seen == sorted(seen)
    assert "gone@acme.example.com" not in seen

    all_users = api.get(
        USERS, headers=headers, params={"include_inactive": True, "limit": 50}
    ).json()
    assert len(all_users["items"]) == 9
    found = api.get(USERS, headers=headers, params={"q": "bulk3"}).json()["items"]
    assert [u["email"] for u in found] == ["bulk3@acme.example.com"]
    assert api.get(USERS, headers=headers, params={"cursor": "not-a-cursor"}).status_code == 400
    assert (
        api.get(USERS, headers=headers, params={"q": "%"}).status_code == 200
    )  # wildcard is escaped


def test_directory_is_available_to_members(
    api: TestClient, db: DbHelper, org: dict[str, SeedUser]
) -> None:
    db.user(org["owner"].org_id, email="inactive@acme.example.com", active=False)
    response = api.get("/api/v1/org/directory", headers=login(api, org["member"]))
    assert response.status_code == 200
    entries = response.json()
    assert set(entries[0]) == {"id", "email", "full_name"}  # no roles or login metadata
    assert "inactive@acme.example.com" not in {e["email"] for e in entries}


def test_audit_log(api: TestClient, org: dict[str, SeedUser]) -> None:
    headers = login(api, org["owner"])
    for i in range(3):
        api.post(USERS, headers=headers, json=_new_user(email=f"audit{i}@acme.example.com"))
    first = api.get("/api/v1/org/audit-log", headers=headers, params={"limit": 2}).json()
    assert [e["action"] for e in first["items"]] == ["user.create", "user.create"]  # newest first
    assert first["items"][0]["request_id"]
    second = api.get(
        "/api/v1/org/audit-log",
        headers=headers,
        params={"limit": 2, "cursor": first["next_cursor"]},
    ).json()
    assert first["items"][-1]["id"] > second["items"][0]["id"]
    logins = api.get(
        "/api/v1/org/audit-log", headers=headers, params={"action": "auth.login"}
    ).json()
    assert logins["items"] and {e["action"] for e in logins["items"]} == {"auth.login"}
