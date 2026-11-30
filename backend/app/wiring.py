"""Builds concrete adapters from settings (shared by the API and the workers)."""

from __future__ import annotations

from dataclasses import dataclass

from qdrant_client import AsyncQdrantClient

from app.adapters.qdrant_index import QdrantVectorIndex, collection_name
from app.adapters.storage import LocalFileStorage, S3Storage
from app.core.config import LLMProviderName, Settings, StorageBackend
from app.ports.embeddings import EmbeddingModel, SparseEncoder, TokenCounter
from app.ports.llm import LLMProvider
from app.ports.reranker import Reranker
from app.ports.storage import ObjectStorage


@dataclass(frozen=True, slots=True)
class QueryModels:
    """Models the API needs at query time (documents are embedded by the workers)."""

    embedder: EmbeddingModel
    sparse: SparseEncoder
    reranker: Reranker | None
    counter: TokenCounter


def build_query_models(settings: Settings) -> QueryModels:
    from app.adapters.embeddings import FastEmbedDense, FastEmbedSparse, HuggingFaceTokenCounter
    from app.adapters.reranker import FastEmbedReranker

    cache = settings.model_cache_dir
    return QueryModels(
        embedder=FastEmbedDense(settings.embedding_model, cache_dir=cache),
        sparse=FastEmbedSparse(settings.sparse_model, cache_dir=cache),
        reranker=FastEmbedReranker(settings.reranker_model, cache_dir=cache),
        counter=HuggingFaceTokenCounter(settings.embedding_model),
    )


def build_llm(settings: Settings) -> LLMProvider:
    if settings.llm_provider is LLMProviderName.FAKE:
        from app.llm.fake_provider import FakeLLM

        return FakeLLM()
    from app.llm.anthropic_provider import AnthropicProvider

    return AnthropicProvider(
        model=settings.llm_model,
        effort=settings.llm_effort,
        max_tokens=settings.llm_max_tokens,
        refusal_fallback=settings.llm_refusal_fallback,
        # None: the SDK resolves credentials from its own environment variables.
        api_key=settings.anthropic_api_key.get_secret_value()
        if settings.anthropic_api_key
        else None,
        timeout_s=settings.llm_timeout_seconds,
    )


def build_storage(settings: Settings) -> ObjectStorage:
    if settings.storage_backend is StorageBackend.S3:
        assert settings.s3_bucket is not None  # enforced by Settings validation
        return S3Storage(
            settings.s3_bucket, region=settings.s3_region, kms_key_id=settings.s3_kms_key_id
        )
    return LocalFileStorage(settings.local_storage_path)


def build_vector_index(settings: Settings, *, dense_dimension: int | None) -> QdrantVectorIndex:
    client = AsyncQdrantClient(
        url=settings.qdrant_url,
        api_key=settings.qdrant_api_key.get_secret_value() if settings.qdrant_api_key else None,
        timeout=30,
    )
    return QdrantVectorIndex(
        client,
        collection=collection_name(settings.qdrant_collection_prefix, settings.embedding_model),
        dense_dimension=dense_dimension,
    )
