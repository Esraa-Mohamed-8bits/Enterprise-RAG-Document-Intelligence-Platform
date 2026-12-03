# NexaDocs AI — Enterprise RAG & Document Intelligence Platform

NexaDocs AI is a multi-tenant platform where organisations can upload, organise, search
and ask questions about their business documents. Answers come only from documents the
asking user is allowed to read, cite exact pages and excerpts, and say so when the
evidence is insufficient or the documents disagree. The retrieval and answer quality is
measured with a reproducible evaluation framework.

> **Status: Phase 5 of 9 complete.** Working backend: authentication, tenancy, roles,
> audit logging, the document ingestion pipeline (OCR, chunking, embeddings, Qdrant),
> hybrid search with reranking, grounded question answering with validated citations,
> document comparison and question generation, and a retrieval evaluation framework.
> **Retrieval** has been evaluated on a small synthetic dataset
> ([report](docs/evaluation-report.md)); **answer quality has not** — that needs a live
> LLM run, which has not been done. The frontend is not implemented yet.

## What exists today

| Area | State |
|---|---|
| Design documents (requirements, architecture, ADRs, schema, API, pipelines, security, evaluation, roadmap, costs) | ✅ `docs/` |
| FastAPI service skeleton: settings with fail-fast secret validation, JSON logging with secret redaction, a single error envelope, request IDs, security headers, liveness/readiness probes (PostgreSQL, Redis, Qdrant) | ✅ `backend/app` |
| Domain types (`AccessScope`, which fails closed) and ports for LLM, embeddings, reranker, vector index and storage | ✅ `backend/app/domain`, `backend/app/ports` |
| PostgreSQL schema for identity and tenancy as SQLAlchemy models + Alembic migration (tested up/down and against the models) | ✅ `backend/app/db`, `backend/migrations` |
| Authentication: argon2id passwords, 15-min JWT access tokens, rotating refresh tokens with reuse detection, account lockout, password change | ✅ `/api/v1/auth/*` |
| Organisations, users, workspaces, memberships, collections with role-based access control | ✅ `/api/v1/org/*`, `/api/v1/workspaces/*` |
| Rate limiting (Redis) and an append-only audit log | ✅ |
| Bootstrap CLI for the first organisation and owner | ✅ `python -m app.cli bootstrap` |
| Document ingestion: upload validation (type sniffing, size limits, ZIP-bomb checks, dedupe), PDF/DOCX/TXT/MD/CSV extraction with Tesseract OCR for scanned pages, cleaning, structure-aware chunking, BGE + BM25 embeddings (fastembed/ONNX), Qdrant indexing, re-indexing, deletion with purge, per-document permissions, status events (SSE) | ✅ `/api/v1/.../documents`, `backend/app/ingestion` |
| Celery workers (crash-safe, idempotent jobs, retries, reconciler) | ✅ `backend/app/workers` |
| Measured ingestion throughput | ✅ [benchmark](docs/benchmarks/ingestion.md) |
| Tests: 304, run against real PostgreSQL, Redis, Qdrant, the real embedding and reranker models and Tesseract. They cover unit, API, property-based (chunking, JSON streaming), migration, concurrency, crash recovery, isolation, citation validation, prompt-injection framing and end-to-end retrieval. The Claude adapter is tested against the real SDK with a mocked transport; no live API call was made. Strict mypy and ruff | ✅ `backend/tests` |
| Docker Compose (PostgreSQL, Redis, Qdrant, migrations, API, worker, beat), multi-target Dockerfile (lean API image, worker image with Tesseract and models built in, both non-root), GitHub Actions CI | ✅ |
| Retrieval: dense + BM25 hybrid (RRF or weighted), metadata filters, follow-up condensation, multi-query, cross-encoder reranking, compression, sufficiency gate, one rewrite-and-retry, authorization re-checked in PostgreSQL | ✅ `backend/app/retrieval` |
| Grounded answers with Claude (`claude-opus-5-5`, structured output, streaming, refusal fallback): citations, verbatim evidence, conflicts, "insufficient information", server-side validation | ✅ `POST /api/v1/conversations/{id}/messages` (SSE or JSON) |
| Search with history, conversations, feedback, document summaries and structured extraction, usage/cost accounting with per-organization budgets | ✅ `/api/v1/search`, `/api/v1/documents/{id}/summarize`, `/extract` |
| Document comparison (cited, typed differences) and question generation (verbatim-quote checked, review required) | ✅ `/api/v1/documents/compare`, `/documents/{id}/questions` |
| Evaluation framework: synthetic dataset (35 documents, 128 questions, dev/test split), span-based graded relevance, Recall/Precision/MRR/nDCG, bootstrap CIs, paired permutation tests, experiment runner, generated report. It found and fixed a reranking bug (Recall@5 0.763 → 0.933 on dev) | ✅ `backend/evaluation`, [report](docs/evaluation-report.md) |
| Answer-quality evaluation (faithfulness, citation correctness) | ⏳ implemented, not run (needs an API key) |
| Frontend, LLM tracing, hardening, deployment | ⏳ Phases 6–9 ([roadmap](docs/09-roadmap.md)) |

## Architecture at a glance

```mermaid
flowchart LR
    UI[React SPA] --> API[FastAPI API]
    API --> PG[(PostgreSQL<br/>source of truth + ACLs)]
    API --> QD[(Qdrant<br/>dense + BM25)]
    API --> RD[(Redis)]
    API --> LLM[LLM provider]
    RD --> WK[Celery workers<br/>parse · OCR · chunk · embed]
    WK --> PG & QD & S3[(S3 / local storage)]
```

It is a modular monolith built from ports and adapters. The API and the workers share one
codebase and scale independently. Access control is enforced at three layers: the
authorization scope is built from PostgreSQL, the vector index always applies a tenant
filter, and an SQL check runs again when chunk text is loaded. Details are in
[01-architecture](docs/01-architecture.md) and [07-security](docs/07-security.md).

## Documentation

| # | Document |
|---|---|
| 00 | [Requirements analysis](docs/00-requirements.md) |
| 01 | [System architecture & diagrams](docs/01-architecture.md) |
| 02 | [Technology comparison & decisions (ADRs)](docs/02-technology-decisions.md) |
| 03 | [Database schema (DDL, ERD, Qdrant layout)](docs/03-database-schema.md) |
| 04 | [API contracts](docs/04-api-contracts.md) |
| 05 | [Ingestion pipeline](docs/05-ingestion-pipeline.md) |
| 06 | [Retrieval & answer generation](docs/06-retrieval-and-generation.md) |
| 07 | [Security design](docs/07-security.md) |
| 08 | [Evaluation framework](docs/08-evaluation-plan.md) · [evaluation report](docs/evaluation-report.md) |
| 09 | [Development roadmap](docs/09-roadmap.md) |
| 10 | [API keys, infrastructure & costs](docs/10-costs-and-infrastructure.md) |

## Quick start

### Run the backend locally (Python 3.12+)

```bash
make install
```

```bash
make check
```

`make check` runs ruff, strict mypy and the tests. Without database settings, only the
tests that need no services run; the rest are skipped.

To also run the API, migration and Redis tests, point them at a PostgreSQL server
whose user may create databases (each test session creates and drops its own) and at
a Redis instance:

```bash
NEXA_TEST_DATABASE_URL=postgresql://user:pass@localhost:5432/postgres NEXA_TEST_REDIS_URL=redis://localhost:6379/1 make test
```

The vector-index contract tests and the end-to-end test also need a Qdrant server,
Tesseract (`apt install tesseract-ocr`), and permission to download the embedding models
on first run:

```bash
NEXA_TEST_QDRANT_URL=http://localhost:6333 NEXA_TEST_QDRANT_API_KEY=your-key NEXA_TEST_MODELS=1 make test
```

### Run the full stack with Docker Compose

```bash
cp .env.example .env
```

Edit `.env` and replace every `change-me` value. Compose refuses to start when a
required secret is missing. Then:

```bash
make up
```

```bash
curl -s localhost:8000/api/v1/health/ready
```

Compose runs the database migrations before the API starts. There is no public
sign-up, so create the first organisation and its owner with the CLI. It prompts
for the password (or reads `NEXA_BOOTSTRAP_PASSWORD`) and never takes it as an argument:

```bash
docker compose run --rm api python -m app.cli bootstrap --org-name "Acme Corp" --org-slug acme --email owner@acme.example.com --full-name "Ada Owner"
```

Then log in at `POST /api/v1/auth/login`, create a workspace, and upload documents with
`POST /api/v1/workspaces/{id}/documents`. The `worker` service processes them, and
`GET /api/v1/documents/{id}/events` streams their progress. Interactive API docs are at
http://localhost:8000/api/v1/docs.

## Configuration

All settings are `NEXA_*` environment variables (see [`.env.example`](.env.example) and
`backend/app/core/config.py`). Secrets have no defaults. In `staging` and `production`
the service refuses to start when it finds placeholder secrets, a JWT secret shorter
than 32 characters, a wildcard CORS origin, the fake LLM provider, or a missing LLM API
key.

## Engineering rules

- Document contents are untrusted data and are never treated as instructions.
- No credential is hardcoded. Secrets are read from the environment or AWS Secrets Manager.
- No evaluation number is written by hand. Reports are generated from recorded runs.
- Each component is tested before the next phase builds on it.

## Licence

MIT. See [LICENSE](LICENSE).
