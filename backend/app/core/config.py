"""Application configuration.

All configuration comes from environment variables (or a local ``.env`` file in
development). Secrets are typed as :class:`pydantic.SecretStr` so they are never
rendered by ``repr``/logging, and none of them has a default value: a missing
secret fails fast at startup instead of silently falling back to a known value.
"""

from __future__ import annotations

from enum import StrEnum
from functools import lru_cache
from typing import Annotated, Literal, Self

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

# Substrings that indicate a placeholder secret copied from .env.example.
_PLACEHOLDER_MARKERS = ("change-me", "changeme", "placeholder", "example", "secret123")
_MIN_JWT_SECRET_LENGTH = 32


class Environment(StrEnum):
    LOCAL = "local"
    TEST = "test"
    STAGING = "staging"
    PRODUCTION = "production"


class StorageBackend(StrEnum):
    LOCAL = "local"
    S3 = "s3"


class LLMProviderName(StrEnum):
    ANTHROPIC = "anthropic"
    FAKE = "fake"  # deterministic provider for tests / offline development


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="NEXA_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- Service -----------------------------------------------------------
    app_name: str = "NexaDocs AI"
    environment: Environment = Environment.LOCAL
    log_level: str = "INFO"
    log_json: bool = True
    api_prefix: str = "/api/v1"
    enable_docs: bool = True
    cors_origins: Annotated[list[str], NoDecode] = Field(default_factory=list)

    # --- Datastores (URLs may embed credentials -> SecretStr) ---------------
    database_url: SecretStr
    redis_url: SecretStr
    qdrant_url: str = "http://localhost:6333"
    qdrant_api_key: SecretStr | None = None

    # --- Auth --------------------------------------------------------------
    jwt_secret: SecretStr
    jwt_access_ttl_seconds: int = Field(default=900, ge=60, le=3600)
    jwt_refresh_ttl_seconds: int = Field(default=60 * 60 * 24 * 7, ge=3600)
    jwt_issuer: str = "nexadocs"
    jwt_audience: str = "nexadocs-api"
    # None = secure cookies only when deployed (staging/production).
    refresh_cookie_secure: bool | None = None
    max_failed_logins: int = Field(default=5, ge=1, le=100)
    lockout_seconds: int = Field(default=900, ge=60)
    password_min_length: int = Field(default=12, ge=8, le=128)

    # --- Object storage ----------------------------------------------------
    storage_backend: StorageBackend = StorageBackend.LOCAL
    local_storage_path: str = "./storage"
    s3_bucket: str | None = None
    s3_region: str | None = None
    s3_kms_key_id: str | None = None

    # --- Ingestion ---------------------------------------------------------
    max_upload_mb: int = Field(default=50, ge=1, le=1024)
    # 448 + a heading prefix capped at 48 tokens stays within the 512-token input of
    # BERT-style embedders (e.g. bge-small), so nothing is silently truncated.
    # "structure": section/sentence-aware (default); "fixed": token windows (baseline).
    chunking_strategy: Literal["structure", "fixed"] = "structure"
    chunk_size_tokens: int = Field(default=448, ge=64, le=4096)
    chunk_overlap_tokens: int = Field(default=64, ge=0)
    heading_prefix_max_tokens: int = Field(default=48, ge=0, le=256)
    ingest_timeout_seconds: int = Field(default=900, ge=30)
    job_lease_seconds: int = Field(default=1800, ge=60)
    max_ingest_attempts: int = Field(default=3, ge=1, le=10)
    max_pdf_pages: int = Field(default=2000, ge=1)
    docx_max_uncompressed_mb: int = Field(default=200, ge=1)
    docx_max_compression_ratio: int = Field(default=100, ge=2)
    ocr_enabled: bool = True
    ocr_language: str = "eng"
    ocr_dpi: int = Field(default=300, ge=72, le=600)
    ocr_min_chars_per_page: int = Field(default=25, ge=0)
    ocr_page_timeout_seconds: int = Field(default=60, ge=5)

    # --- Models ------------------------------------------------------------
    llm_provider: LLMProviderName = LLMProviderName.ANTHROPIC
    llm_model: str = "claude-opus-5-5"
    anthropic_api_key: SecretStr | None = None
    # Thinking is always on for claude-opus-5-5; effort controls its depth and cost.
    llm_effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    llm_max_tokens: int = Field(default=32000, ge=256, le=128000)
    llm_timeout_seconds: float = Field(default=180.0, ge=5)
    # Server-side refusal fallbacks (beta): if the model declines, the API retries on a
    # fallback model inside the same call.
    llm_refusal_fallback: bool = True
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    sparse_model: str = "Qdrant/bm25"
    embedding_batch_size: int = Field(default=32, ge=1, le=512)
    model_cache_dir: str | None = None  # fastembed / tokenizer cache; None = library default
    qdrant_collection_prefix: str = "chunks"
    reranker_model: str = "Xenova/ms-marco-MiniLM-L-6-v2"

    # --- Retrieval defaults (overridable per request by evaluators) ----------
    retrieval_candidates: int = Field(default=50, ge=1, le=500)
    rerank_candidates: int = Field(default=20, ge=1, le=200)  # CPU latency, see docs/benchmarks
    rerank_top_k: int = Field(default=8, ge=1, le=50)
    max_chunks_per_document: int = Field(default=4, ge=1, le=50)
    context_token_budget: int = Field(default=6000, ge=256, le=200000)
    min_rerank_score: float | None = None  # sufficiency gate; calibrated in the evaluation phase
    history_turns: int = Field(default=6, ge=0, le=50)

    # --- Rate limiting -----------------------------------------------------
    rate_limit_per_minute: int = Field(default=60, ge=1)
    login_rate_limit_per_minute: int = Field(default=10, ge=1)
    search_rate_limit_per_minute: int = Field(default=60, ge=1)
    chat_rate_limit_per_minute: int = Field(default=20, ge=1)

    # --- Readiness ---------------------------------------------------------
    readiness_timeout_seconds: float = Field(default=2.0, gt=0, le=30)

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        if isinstance(value, str):
            return [o.strip() for o in value.split(",") if o.strip()]
        return value

    @field_validator("log_level")
    @classmethod
    def _normalise_log_level(cls, value: str) -> str:
        level = value.upper()
        if level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError(f"invalid log level: {value}")
        return level

    @model_validator(mode="after")
    def _validate_consistency(self) -> Self:
        if self.chunk_overlap_tokens >= self.chunk_size_tokens:
            raise ValueError("chunk_overlap_tokens must be smaller than chunk_size_tokens")

        if len(self.jwt_secret.get_secret_value()) < _MIN_JWT_SECRET_LENGTH:
            raise ValueError(f"jwt_secret must be at least {_MIN_JWT_SECRET_LENGTH} characters")

        if self.storage_backend is StorageBackend.S3 and not self.s3_bucket:
            raise ValueError("s3_bucket is required when storage_backend=s3")

        if self.is_deployed:
            self._validate_deployed()
        return self

    def _validate_deployed(self) -> None:
        """Stricter rules for staging/production deployments."""
        if _looks_like_placeholder(self.jwt_secret):
            raise ValueError("jwt_secret looks like a placeholder value")
        if "*" in self.cors_origins:
            raise ValueError("wildcard CORS origin is not allowed outside local/test")
        if self.qdrant_api_key is not None and not self.qdrant_url.startswith("https://"):
            raise ValueError("qdrant_url must use https:// when an API key is configured")
        if self.llm_provider is LLMProviderName.FAKE:
            raise ValueError("the fake LLM provider cannot be used outside local/test")
        if self.llm_provider is LLMProviderName.ANTHROPIC and self.anthropic_api_key is None:
            raise ValueError("anthropic_api_key is required when llm_provider=anthropic")

    @property
    def is_deployed(self) -> bool:
        return self.environment in (Environment.STAGING, Environment.PRODUCTION)

    @property
    def cookie_secure(self) -> bool:
        if self.refresh_cookie_secure is not None:
            return self.refresh_cookie_secure
        return self.is_deployed

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024


def _looks_like_placeholder(secret: SecretStr) -> bool:
    raw = secret.get_secret_value().lower()
    return any(marker in raw for marker in _PLACEHOLDER_MARKERS)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Process-wide settings singleton (overridable in tests via dependency overrides)."""
    return Settings()
