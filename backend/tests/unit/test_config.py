from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.core.config import Environment, Settings
from tests.conftest import TEST_JWT_SECRET, make_settings


def test_defaults_are_sane() -> None:
    s = make_settings()
    assert s.environment is Environment.TEST
    assert s.chunk_overlap_tokens < s.chunk_size_tokens
    assert s.max_upload_bytes == 50 * 1024 * 1024


def test_secrets_are_not_rendered() -> None:
    s = make_settings()
    rendered = repr(s) + str(s.model_dump())
    assert TEST_JWT_SECRET not in rendered
    assert "pw@localhost" not in rendered


def test_required_secrets_have_no_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("NEXA_DATABASE_URL", "NEXA_REDIS_URL", "NEXA_JWT_SECRET"):
        monkeypatch.delenv(var, raising=False)
    with pytest.raises(ValidationError) as exc:
        Settings(_env_file=None)
    missing = {e["loc"][0] for e in exc.value.errors()}
    assert {"database_url", "redis_url", "jwt_secret"} <= missing


def test_reads_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NEXA_DATABASE_URL", "postgresql://a:b@db/x")
    monkeypatch.setenv("NEXA_REDIS_URL", "redis://r:6379/0")
    monkeypatch.setenv("NEXA_JWT_SECRET", TEST_JWT_SECRET)
    monkeypatch.setenv("NEXA_CORS_ORIGINS", "http://a.test, http://b.test")
    s = Settings(_env_file=None)
    assert s.cors_origins == ["http://a.test", "http://b.test"]


def test_short_jwt_secret_rejected() -> None:
    with pytest.raises(ValidationError, match="at least 32"):
        make_settings(jwt_secret="short")


def test_overlap_must_be_smaller_than_chunk() -> None:
    with pytest.raises(ValidationError, match="chunk_overlap_tokens"):
        make_settings(chunk_size_tokens=128, chunk_overlap_tokens=128)


def test_s3_backend_requires_bucket() -> None:
    with pytest.raises(ValidationError, match="s3_bucket"):
        make_settings(storage_backend="s3")


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"jwt_secret": "change-me-change-me-change-me-change-me"}, "placeholder"),
        ({"cors_origins": ["*"], "llm_provider": "anthropic", "anthropic_api_key": "k"}, "CORS"),
        ({"llm_provider": "fake"}, "fake LLM"),
        ({"llm_provider": "anthropic"}, "anthropic_api_key"),
        (
            {
                "llm_provider": "anthropic",
                "anthropic_api_key": "k",
                "qdrant_api_key": "q",
                "qdrant_url": "http://qdrant.internal:6333",
            },
            "https",
        ),
    ],
)
def test_production_guards(overrides: dict[str, object], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        make_settings(environment="production", **overrides)


def test_valid_production_config() -> None:
    s = make_settings(
        environment="production",
        llm_provider="anthropic",
        anthropic_api_key="sk-test-not-real",
        cors_origins=["https://app.nexadocs.test"],
    )
    assert s.is_deployed
