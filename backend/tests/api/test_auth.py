from __future__ import annotations

from datetime import UTC, datetime, timedelta

import jwt
from fastapi.testclient import TestClient

from app.services.auth import INVALID_CREDENTIALS
from tests.api.conftest import DbHelper, login
from tests.conftest import TEST_JWT_SECRET

ME = "/api/v1/auth/me"
LOGIN = "/api/v1/auth/login"
REFRESH = "/api/v1/auth/refresh"
LOGOUT = "/api/v1/auth/logout"


def _login_raw(api: TestClient, email: str, password: str) -> object:
    return api.post(LOGIN, json={"email": email, "password": password})


def test_login_returns_token_and_secure_refresh_cookie(api: TestClient, db: DbHelper) -> None:
    user = db.user(db.org())
    response = api.post(LOGIN, json={"email": user.email, "password": user.password})
    assert response.status_code == 200
    body = response.json()
    assert body["token_type"] == "bearer" and body["expires_in"] == 900
    cookie = response.headers["set-cookie"]
    assert "nexa_refresh=" in cookie
    assert "HttpOnly" in cookie and "SameSite=strict" in cookie and "Path=/api/v1/auth" in cookie
    assert body["access_token"] not in cookie
    assert db.audit_actions(user.org_id) == ["auth.login"]


def test_login_is_case_insensitive_on_email(api: TestClient, db: DbHelper) -> None:
    user = db.user(db.org(), email="Mixed.Case@acme.example.com")
    response = api.post(
        LOGIN, json={"email": "mixed.case@ACME.example.com", "password": user.password}
    )
    assert response.status_code == 200


def test_refresh_token_is_stored_hashed(api: TestClient, db: DbHelper) -> None:
    user = db.user(db.org())
    login(api, user)
    raw = api.cookies["nexa_refresh"]
    stored = db.sql("SELECT token_hash FROM refresh_tokens WHERE user_id = $1", user.id)
    assert len(stored) == 1 and raw.encode() not in bytes(stored[0]["token_hash"])


def test_wrong_password_and_unknown_email_look_identical(api: TestClient, db: DbHelper) -> None:
    user = db.user(db.org())
    wrong = api.post(LOGIN, json={"email": user.email, "password": "not-the-password"})
    unknown = api.post(LOGIN, json={"email": "nobody@acme.example.com", "password": "whatever-123"})
    assert wrong.status_code == unknown.status_code == 401
    assert (
        wrong.json()["error"]["message"]
        == unknown.json()["error"]["message"]
        == INVALID_CREDENTIALS
    )
    assert wrong.headers["www-authenticate"] == "Bearer"


def test_lockout_after_repeated_failures(api: TestClient, db: DbHelper) -> None:
    user = db.user(db.org())  # api fixture: max_failed_logins=3
    for _ in range(3):
        assert (
            api.post(LOGIN, json={"email": user.email, "password": "wrong-password"}).status_code
            == 401
        )
    # Correct password is refused while locked, with the same generic message.
    locked = api.post(LOGIN, json={"email": user.email, "password": user.password})
    assert locked.status_code == 401
    assert locked.json()["error"]["message"] == INVALID_CREDENTIALS
    assert "auth.locked" in db.audit_actions(user.org_id)

    db.sql("UPDATE users SET locked_until = now() - interval '1 second' WHERE id = $1", user.id)
    assert api.post(LOGIN, json={"email": user.email, "password": user.password}).status_code == 200


def test_inactive_user_cannot_log_in(api: TestClient, db: DbHelper) -> None:
    user = db.user(db.org(), active=False)
    assert api.post(LOGIN, json={"email": user.email, "password": user.password}).status_code == 401


def test_login_validation_does_not_echo_password(api: TestClient) -> None:
    response = api.post(LOGIN, json={"email": "not-an-email", "password": "hunter2-secret"})
    assert response.status_code == 422
    assert "hunter2-secret" not in response.text


def test_login_rate_limited(api: TestClient, db: DbHelper) -> None:
    user = db.user(db.org(), email="target@acme.example.com")
    statuses = [
        api.post(LOGIN, json={"email": user.email, "password": "guess-xxxxx"}).status_code
        for _ in range(25)
    ]
    assert 429 in statuses  # api fixture: 20/min per account
    limited = api.post(LOGIN, json={"email": user.email, "password": user.password})
    assert limited.status_code == 429
    assert int(limited.headers["retry-after"]) >= 1
    assert limited.json()["error"]["code"] == "rate_limited"


def test_me_requires_valid_token(api: TestClient, db: DbHelper) -> None:
    user = db.user(db.org())
    assert api.get(ME).status_code == 401
    assert api.get(ME, headers={"Authorization": "Bearer garbage"}).status_code == 401
    assert api.get(ME, headers={"Authorization": "Basic Zm9vOmJhcg=="}).status_code == 401
    me = api.get(ME, headers=login(api, user))
    assert me.status_code == 200
    assert me.json()["email"] == user.email


def _forge(
    claims: dict[str, object], secret: str = TEST_JWT_SECRET, alg: str = "HS256"
) -> dict[str, str]:
    return {"Authorization": f"Bearer {jwt.encode(claims, secret, algorithm=alg)}"}


def test_forged_and_expired_tokens_rejected(api: TestClient, db: DbHelper) -> None:
    user = db.user(db.org())
    now = datetime.now(UTC)
    good = {
        "sub": str(user.id),
        "org": str(user.org_id),
        "typ": "access",
        "iss": "nexadocs",
        "aud": "nexadocs-api",
        "iat": now,
        "nbf": now,
        "exp": now + timedelta(minutes=5),
        "jti": "x",
        "pwv": 0,
    }
    assert (
        api.get(ME, headers=_forge(good)).status_code == 200
    )  # sanity: forging works with the key

    assert (
        api.get(
            ME, headers=_forge(good, secret="another-secret-of-sufficient-length-123")
        ).status_code
        == 401
    )
    assert (
        api.get(ME, headers=_forge({**good, "exp": now - timedelta(seconds=1)})).status_code == 401
    )
    assert api.get(ME, headers=_forge({**good, "aud": "other-service"})).status_code == 401
    assert api.get(ME, headers=_forge({**good, "iss": "someone-else"})).status_code == 401
    assert api.get(ME, headers=_forge({**good, "typ": "refresh"})).status_code == 401
    assert api.get(ME, headers=_forge({**good, "pwv": 1})).status_code == 401
    other_org = db.org()
    assert api.get(ME, headers=_forge({**good, "org": str(other_org)})).status_code == 401
    unsigned = jwt.encode(good, key=None, algorithm="none")  # type: ignore[arg-type]
    assert api.get(ME, headers={"Authorization": f"Bearer {unsigned}"}).status_code == 401


def test_refresh_rotates_token(api: TestClient, db: DbHelper) -> None:
    user = db.user(db.org())
    login(api, user)
    first = api.cookies["nexa_refresh"]
    response = api.post(REFRESH)
    assert response.status_code == 200
    second = api.cookies["nexa_refresh"]
    assert second != first
    assert (
        api.get(
            ME, headers={"Authorization": f"Bearer {response.json()['access_token']}"}
        ).status_code
        == 200
    )


def test_refresh_token_reuse_revokes_family(api: TestClient, db: DbHelper) -> None:
    user = db.user(db.org())
    login(api, user)
    stolen = api.cookies["nexa_refresh"]
    assert api.post(REFRESH).status_code == 200  # legitimate rotation
    current = api.cookies["nexa_refresh"]

    api.cookies.clear()
    api.cookies.set("nexa_refresh", stolen, path="/api/v1/auth")
    replay = api.post(REFRESH)
    assert replay.status_code == 401
    assert "auth.refresh_reuse_detected" in db.audit_actions(user.org_id)

    # The legitimate (newer) token of the same family is revoked as well.
    api.cookies.clear()
    api.cookies.set("nexa_refresh", current, path="/api/v1/auth")
    assert api.post(REFRESH).status_code == 401


def test_refresh_without_or_with_unknown_cookie(api: TestClient) -> None:
    assert api.post(REFRESH).status_code == 401
    api.cookies.set("nexa_refresh", "made-up", path="/api/v1/auth")
    assert api.post(REFRESH).status_code == 401


def test_expired_refresh_token_rejected(api: TestClient, db: DbHelper) -> None:
    user = db.user(db.org())
    login(api, user)
    db.sql("UPDATE refresh_tokens SET expires_at = now() - interval '1 second'")
    assert api.post(REFRESH).status_code == 401


def test_logout_revokes_refresh_token(api: TestClient, db: DbHelper) -> None:
    user = db.user(db.org())
    login(api, user)
    token = api.cookies["nexa_refresh"]
    response = api.post(LOGOUT)
    assert response.status_code == 204
    assert (
        'nexa_refresh=""' in response.headers["set-cookie"]
        or "Max-Age=0" in response.headers["set-cookie"]
    )
    api.cookies.clear()
    api.cookies.set("nexa_refresh", token, path="/api/v1/auth")
    assert api.post(REFRESH).status_code == 401
    assert "auth.logout" in db.audit_actions(user.org_id)


def test_deactivation_takes_effect_immediately(api: TestClient, db: DbHelper) -> None:
    user = db.user(db.org())
    headers = login(api, user)
    db.sql("UPDATE users SET is_active = false WHERE id = $1", user.id)
    assert api.get(ME, headers=headers).status_code == 401
    assert api.post(REFRESH).status_code == 401


def test_change_password(api: TestClient, db: DbHelper) -> None:
    user = db.user(db.org())
    headers = login(api, user)
    url = "/api/v1/auth/change-password"

    wrong = api.post(
        url, headers=headers, json={"current_password": "nope", "new_password": "x" * 20}
    )
    assert wrong.status_code == 401

    weak = api.post(
        url, headers=headers, json={"current_password": user.password, "new_password": "short"}
    )
    assert weak.status_code == 422 and "short" not in weak.text

    same = api.post(
        url,
        headers=headers,
        json={"current_password": user.password, "new_password": user.password},
    )
    assert same.status_code == 422

    old_refresh = api.cookies["nexa_refresh"]
    new_password = "a-completely-new-passphrase"
    ok = api.post(
        url, headers=headers, json={"current_password": user.password, "new_password": new_password}
    )
    assert ok.status_code == 204, ok.text

    assert api.get(ME, headers=headers).status_code == 401  # old access token rejected
    api.cookies.clear()
    api.cookies.set("nexa_refresh", old_refresh, path="/api/v1/auth")
    assert api.post(REFRESH).status_code == 401  # sessions revoked
    assert api.post(LOGIN, json={"email": user.email, "password": user.password}).status_code == 401
    assert api.post(LOGIN, json={"email": user.email, "password": new_password}).status_code == 200
    assert "auth.password_changed" in db.audit_actions(user.org_id)
