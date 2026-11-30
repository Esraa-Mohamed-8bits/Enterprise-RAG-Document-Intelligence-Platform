"""Ports (interfaces) for every external capability.

The application core depends only on these protocols; concrete adapters
(Anthropic, fastembed, Qdrant, S3, ...) are wired at startup. This keeps the
retrieval pipeline swappable for experiments (embedding model A vs B, Qdrant vs
pgvector) and testable with in-memory fakes.
"""

from app.ports.embeddings import EmbeddingModel, SparseEncoder, TokenCounter
from app.ports.llm import LLMMessage, LLMProvider, LLMResult, LLMUsage
from app.ports.reranker import Reranker
from app.ports.storage import ObjectStorage, StoredObject
from app.ports.vector_index import VectorIndex

__all__ = [
    "EmbeddingModel",
    "LLMMessage",
    "LLMProvider",
    "LLMResult",
    "LLMUsage",
    "ObjectStorage",
    "Reranker",
    "SparseEncoder",
    "StoredObject",
    "TokenCounter",
    "VectorIndex",
]
