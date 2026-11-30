from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import jwt
import pytest

from app.core.security import (
    InvalidTokenError,
    create_access_token,
    decode_access_token,
    hash_password,
    hash_refresh_token,
    new_refresh_token,
    validate_password_policy,
    verify_password,
)
from tests.conftest import make_settings


async def test_password_hash_roundtrip() -> None:
    hashed = await hash_password("correct-horse-battery-staple")
    assert hashed.startswith("$argon2id$")
    assert await verify_password("correct-horse-battery-staple", hashed)
    assert not await verify_password("wrong", hashed)
    assert not await verify_password("anything", None)
    assert not await verify_password("anything", "not-a-hash")


@pytest.mark.parametrize(
    ("password", "ok"),
    [
        ("short", False),
        ("x" * 129, False),
        ("jane.doe", False),  # equals local part
        ("Jane.Doe@acme.example.com", False),  # equals email
        ("a sufficiently long passphrase", True),
    ],
)
def test_password_policy(password: str, ok: bool) -> None:
    if ok:
        validate_password_policy(password, email="jane.doe@acme.example.com", min_length=8)
    else:
        with pytest.raises(ValueError):
            validate_password_policy(password, email="jane.doe@acme.example.com", min_length=8)


def test_access_token_roundtrip_and_claims() -> None:
    settings = make_settings()
    user, org = uuid.uuid4(), uuid.uuid4()
    token, ttl = create_access_token(settings, user_id=user, org_id=org, password_version=7)
    claims = decode_access_token(settings, token)
    assert (claims.user_id, claims.org_id, claims.password_version) == (user, org, 7)
    assert ttl == settings.jwt_access_ttl_seconds
    raw = jwt.decode(token, options={"verify_signature": False})
    assert raw["typ"] == "access" and raw["aud"] == "nexadocs-api" and raw["iss"] == "nexadocs"


def test_token_expiry_enforced() -> None:
    settings = make_settings()
    past = datetime.now(UTC) - timedelta(hours=1)
    token, _ = create_access_token(
        settings, user_id=uuid.uuid4(), org_id=uuid.uuid4(), password_version=0, now=past
    )
    with pytest.raises(InvalidTokenError):
        decode_access_token(settings, token)


def test_token_signed_with_other_secret_rejected() -> None:
    other = make_settings(jwt_secret="a-different-secret-that-is-long-enough-123")
    token, _ = create_access_token(
        other, user_id=uuid.uuid4(), org_id=uuid.uuid4(), password_version=0
    )
    with pytest.raises(InvalidTokenError):
        decode_access_token(make_settings(), token)


def test_refresh_tokens_are_random_and_hashed() -> None:
    a, b = new_refresh_token(), new_refresh_token()
    assert a != b and len(a) >= 43
    assert hash_refresh_token(a) == hash_refresh_token(a) != hash_refresh_token(b)
    assert len(hash_refresh_token(a)) == 32
