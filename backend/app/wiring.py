"""Builds concrete adapters from settings (shared by the API and the workers)."""

from __future__ import annotations

from qdrant_client import AsyncQdrantClient

from app.adapters.qdrant_index import QdrantVectorIndex, collection_name
from app.adapters.storage import LocalFileStorage, S3Storage
from app.core.config import Settings, StorageBackend
from app.ports.storage import ObjectStorage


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
