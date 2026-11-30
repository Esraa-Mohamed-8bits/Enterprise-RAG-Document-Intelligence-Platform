# NexaDocs AI — Enterprise RAG & Document Intelligence Platform

NexaDocs AI is a multi-tenant platform where organisations can upload, organise, search
and ask questions about their business documents. Answers come only from documents the
asking user is allowed to read, cite exact pages and excerpts, and say so when the
evidence is insufficient or the documents disagree. The retrieval and answer quality is
measured with a reproducible evaluation framework.

> **Status: Phase 1 of 9 complete** (requirements, architecture and a runnable backend
> skeleton). Document ingestion, retrieval, answering and the frontend are designed
> (see `docs/`) but **not implemented yet**. No evaluation results exist yet. None will
> be published until the evaluation framework produces them.

## What exists today

| Area | State |
|---|---|
| Design documents (requirements, architecture, ADRs, schema, API, pipelines, security, evaluation, roadmap, costs) | ✅ `docs/` |
| FastAPI service skeleton: settings with fail-fast secret validation, JSON logging with secret redaction, a single error envelope, request IDs, security headers, liveness/readiness probes (PostgreSQL, Redis, Qdrant) | ✅ `backend/app` |
| Domain types (`AccessScope`, which fails closed) and ports for LLM, embeddings, reranker, vector index and storage | ✅ `backend/app/domain`, `backend/app/ports` |
| Tests: 39 unit and 1 integration (real PostgreSQL and Redis), strict mypy, ruff | ✅ `backend/tests` |
| Docker Compose (PostgreSQL, Redis, Qdrant, API), Dockerfile (non-root), GitHub Actions CI | ✅ |
| Auth, documents, ingestion, retrieval, chat, evaluation, frontend | ⏳ Phases 2–9 ([roadmap](docs/09-roadmap.md)) |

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
| 08 | [Evaluation plan](docs/08-evaluation-plan.md) |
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

`make check` runs ruff, strict mypy and the unit tests. Unit tests need no running
services.

To run the integration tests against your own PostgreSQL and Redis:

```bash
NEXA_DATABASE_URL=postgresql://user:pass@localhost:5432/nexadocs NEXA_REDIS_URL=redis://localhost:6379/0 NEXA_JWT_SECRET="$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')" make test-integration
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

Interactive API docs are at http://localhost:8000/api/v1/docs.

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
