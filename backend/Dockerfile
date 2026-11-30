# syntax=docker/dockerfile:1.7
# Targets:
#   api     - FastAPI service: query-time ONNX models (embedder, BM25, reranker), no parsers/OCR
#   worker  - Celery ingestion worker (Tesseract OCR + fastembed models baked in)

# ---- builder: wheels for the app and all optional dependencies --------------------
FROM python:3.12-slim AS builder
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /build
COPY pyproject.toml ./
COPY app ./app
RUN pip wheel --wheel-dir /wheels ".[worker]"

# ---- shared runtime base ------------------------------------------------------------
FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --no-create-home app
WORKDIR /srv
RUN mkdir -p /srv/storage && chown app:app /srv/storage

# ---- api ------------------------------------------------------------------------------
FROM base AS api
# Wheels are bind-mounted from the builder stage so they never land in an image layer.
RUN --mount=type=bind,from=builder,source=/wheels,target=/wheels \
    pip install --no-index --find-links=/wheels "nexadocs-backend[ml]"
ENV NEXA_MODEL_CACHE_DIR=/srv/models HF_HOME=/srv/models/hf
ARG EMBEDDING_MODEL=BAAI/bge-small-en-v1.5
ARG SPARSE_MODEL=Qdrant/bm25
ARG RERANKER_MODEL=Xenova/ms-marco-MiniLM-L-6-v2
RUN python -m app.workers.prefetch --embedding-model "$EMBEDDING_MODEL" --sparse-model "$SPARSE_MODEL" \
      --reranker-model "$RERANKER_MODEL" \
 && chown -R app:app /srv/models
COPY alembic.ini ./
COPY migrations ./migrations
USER app
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=3s --start-period=10s --retries=3 \
  CMD python -c "import sys,urllib.request; sys.exit(urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health/live', timeout=2).status != 200)"
CMD ["uvicorn", "--factory", "app.main:app_factory", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]

# ---- worker ---------------------------------------------------------------------------
FROM base AS worker
RUN apt-get update \
 && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng \
 && rm -rf /var/lib/apt/lists/*
RUN --mount=type=bind,from=builder,source=/wheels,target=/wheels \
    pip install --no-index --find-links=/wheels "nexadocs-backend[worker]"
# Models are downloaded at build time so workers start without network access to the Hub.
ENV NEXA_MODEL_CACHE_DIR=/srv/models HF_HOME=/srv/models/hf
ARG EMBEDDING_MODEL=BAAI/bge-small-en-v1.5
ARG SPARSE_MODEL=Qdrant/bm25
RUN python -m app.workers.prefetch --embedding-model "$EMBEDDING_MODEL" --sparse-model "$SPARSE_MODEL" \
 && chown -R app:app /srv/models
USER app
CMD ["celery", "-A", "app.workers.celery_app", "worker", "--queues", "ingest,maintenance", "--concurrency", "2", "--loglevel", "INFO"]
