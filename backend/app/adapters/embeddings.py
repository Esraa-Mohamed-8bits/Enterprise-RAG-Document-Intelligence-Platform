"""fastembed (ONNX Runtime) adapters for dense embeddings, BM25 sparse vectors and
token counting. No PyTorch dependency; models are downloaded from the Hugging Face
Hub on first use (or pre-fetched into the worker image)."""

from __future__ import annotations

from collections.abc import Sequence
from functools import cached_property

from app.domain.retrieval import SparseVector


class FastEmbedDense:
    def __init__(
        self, model_id: str, *, cache_dir: str | None = None, batch_size: int = 32
    ) -> None:
        from fastembed import TextEmbedding

        self._model_id = model_id
        self._batch_size = batch_size
        self._model = TextEmbedding(model_id, cache_dir=cache_dir)

    @property
    def model_id(self) -> str:
        return self._model_id

    @cached_property
    def dimension(self) -> int:
        return len(self.embed_query("dimension probe"))

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [
            v.tolist() for v in self._model.passage_embed(list(texts), batch_size=self._batch_size)
        ]

    def embed_query(self, text: str) -> list[float]:
        return next(iter(self._model.query_embed(text))).tolist()  # type: ignore[no-any-return]


class FastEmbedSparse:
    """BM25 term-frequency vectors (``Qdrant/bm25``); IDF is applied by Qdrant."""

    def __init__(self, model_id: str = "Qdrant/bm25", *, cache_dir: str | None = None) -> None:
        from fastembed import SparseTextEmbedding

        self._model_id = model_id
        self._model = SparseTextEmbedding(model_id, cache_dir=cache_dir)

    @property
    def model_id(self) -> str:
        return self._model_id

    def encode_documents(self, texts: Sequence[str]) -> list[SparseVector]:
        return [
            SparseVector(tuple(int(i) for i in e.indices), tuple(float(v) for v in e.values))
            for e in self._model.embed(list(texts))
        ]

    def encode_query(self, text: str) -> SparseVector:
        e = next(iter(self._model.query_embed(text)))
        return SparseVector(tuple(int(i) for i in e.indices), tuple(float(v) for v in e.values))


class HuggingFaceTokenCounter:
    """Counts tokens with the embedding model's tokenizer (no special tokens)."""

    def __init__(self, model_id: str) -> None:
        from tokenizers import Tokenizer

        self._tokenizer = Tokenizer.from_pretrained(model_id)
        self._tokenizer.no_truncation()

    def count(self, text: str) -> int:
        return len(self._tokenizer.encode(text, add_special_tokens=False).ids)
