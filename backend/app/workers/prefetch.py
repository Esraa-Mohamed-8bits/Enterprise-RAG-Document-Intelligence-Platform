"""Download embedding, sparse and tokenizer models into the cache (used at image build).

Deliberately does not load application settings: building an image must not
require database URLs or secrets.
"""

from __future__ import annotations

import argparse
import os


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--embedding-model", default="BAAI/bge-small-en-v1.5")
    parser.add_argument("--sparse-model", default="Qdrant/bm25")
    args = parser.parse_args()
    cache_dir = os.environ.get("NEXA_MODEL_CACHE_DIR")

    from app.adapters.embeddings import FastEmbedDense, FastEmbedSparse, HuggingFaceTokenCounter

    dense = FastEmbedDense(args.embedding_model, cache_dir=cache_dir)
    sparse = FastEmbedSparse(args.sparse_model, cache_dir=cache_dir)
    counter = HuggingFaceTokenCounter(args.embedding_model)
    print(  # build log output
        f"dense={args.embedding_model} dim={dense.dimension} "
        f"sparse={sparse.model_id} tokens('hello world')={counter.count('hello world')}"
    )


if __name__ == "__main__":
    main()
