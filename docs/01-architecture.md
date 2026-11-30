# 01 — System Architecture

## 1. Style

A **modular monolith API + background workers**, organised as ports & adapters:

- The FastAPI service handles auth, CRUD, search and answering (I/O-bound, async).
- Celery workers handle ingestion and other long jobs (CPU-bound: parsing, OCR, embedding).
- Both share one Python package (`backend/app`) so domain logic, config and
  adapters are written once. They are deployed as separate processes/containers and
  scale independently.
- Every external capability (LLM, embeddings, reranker, vector index, object storage)
  sits behind a protocol in `app/ports/`. The retrieval pipeline depends only on
  these, which is what makes A/B experiments (embedding model, Qdrant vs pgvector)
  and in-memory testing practical.

Microservices were rejected for v1: the team/codebase size does not justify network
boundaries, distributed transactions or per-service deployments. Boundaries are kept
clean inside the package so a service (e.g. ingestion) can be split out later.

## 2. Container view

```mermaid
flowchart LR
    subgraph Client
        UI[React SPA<br/>TypeScript + Tailwind]
    end

    subgraph Edge
        ALB[Load balancer / TLS<br/>AWS ALB + WAF]
    end

    subgraph App["Application tier"]
        API[FastAPI API<br/>auth · CRUD · search · chat SSE]
        WK[Celery workers<br/>parse · OCR · chunk · embed · index]
        BEAT[Celery beat<br/>purge · reconcile · eval schedules]
    end

    subgraph Data["Data tier"]
        PG[(PostgreSQL<br/>source of truth:<br/>tenants, ACLs, docs, chunks text,<br/>conversations, usage, audit)]
        RD[(Redis<br/>broker · rate limits · cache)]
        QD[(Qdrant<br/>dense + sparse BM25 vectors<br/>tenant-scoped payload)]
        S3[(Object storage<br/>S3 / local FS<br/>original files)]
    end

    subgraph External
        LLM[LLM provider<br/>Anthropic Claude API]
        LF[Langfuse<br/>LLM tracing]
        PROM[Prometheus + Grafana]
    end

    UI -->|HTTPS JSON / SSE| ALB --> API
    API --> PG
    API --> RD
    API --> QD
    API -->|presigned URLs| S3
    API --> LLM
    API -->|enqueue| RD
    RD --> WK
    BEAT --> RD
    WK --> PG
    WK --> QD
    WK --> S3
    API -.traces.-> LF
    API -.metrics.-> PROM
    WK -.metrics.-> PROM
```

Embedding and reranking models run **in-process** (API for query embedding and
reranking, workers for document embedding) using Hugging Face models on CPU by
default; a GPU node pool is an optional scaling step (see `10-costs-and-infrastructure.md`).

## 3. Package layout (backend)

```
backend/app/
  core/        config, logging, errors, middleware, request context
  api/v1/      HTTP routers (thin: validation + calling services)
  domain/      framework-free types (AccessScope, Chunk, ScoredChunk, ...)
  ports/       protocols for LLM, embeddings, reranker, vector index, storage
  adapters/    (Phase 2+) anthropic, hf_embeddings, qdrant, s3, local_fs, fakes
  services/    (Phase 2+) auth, authz, documents, ingestion, retrieval, answering, eval
  db/          engine, ORM models, Alembic migrations (Phase 2)
  workers/     (Phase 3) Celery app and tasks
  health/      readiness checks
```

Dependency rule: `api → services → (domain, ports)`; adapters implement ports and are
wired in `main.py`/worker bootstrap. `domain` imports nothing from FastAPI, SQLAlchemy
or vendor SDKs.

## 4. Key flows

### 4.1 Upload & ingestion

```mermaid
sequenceDiagram
    autonumber
    participant U as User
    participant API
    participant PG as PostgreSQL
    participant S3 as Object storage
    participant R as Redis (broker)
    participant W as Worker
    participant Q as Qdrant

    U->>API: POST /workspaces/{ws}/documents (multipart)
    API->>API: authz (editor) · size cap · magic-byte sniff
    API->>API: stream to temp + SHA-256
    API->>PG: duplicate? (workspace_id, sha256)
    alt duplicate
        API-->>U: 409 duplicate (existing document id)
    else new
        API->>S3: put original (server-generated key, SSE-KMS)
        API->>PG: INSERT document(status=queued), ingestion_job(doc, version)
        API->>R: enqueue ingest(job_id)
        API-->>U: 202 Accepted {document_id, status: queued}
    end
    R->>W: ingest(job_id)
    W->>PG: claim job (SELECT ... FOR UPDATE SKIP LOCKED)
    W->>S3: get original
    W->>W: extract → OCR (if needed) → clean → chunk → metadata
    W->>W: embed chunks (batch)
    W->>PG: INSERT chunks (version N)
    W->>Q: upsert points (deterministic ids)
    W->>PG: document.status=indexed, current_version=N (single transaction)
```

The document only becomes visible to retrieval when `status=indexed` is committed
(hydration joins on it), so a crash mid-ingestion never exposes partial data.

### 4.2 Question answering

```mermaid
sequenceDiagram
    autonumber
    participant U as User
    participant API
    participant AZ as AuthZ service
    participant RP as Retrieval pipeline
    participant Q as Qdrant
    participant PG as PostgreSQL
    participant L as LLM

    U->>API: POST /conversations/{id}/messages (SSE)
    API->>AZ: build AccessScope(user) from PostgreSQL
    API->>RP: retrieve(question, history, scope, config)
    RP->>L: condense follow-up → standalone query (if history)
    par dense
        RP->>Q: search dense (filter = scope ∧ user filters)
    and sparse
        RP->>Q: search BM25 sparse (same filter)
    end
    RP->>RP: fuse (RRF) → top 50
    RP->>PG: hydrate chunk text JOIN documents WHERE scope predicate AND status=indexed
    RP->>RP: cross-encoder rerank → top k · sufficiency gate · compress
    alt insufficient evidence
        API-->>U: event: answer {insufficient: true} (no LLM call)
    else
        API->>L: system rules + <sources> untrusted blocks + question (stream)
        L-->>API: tokens
        API-->>U: event: token ...
        API->>API: validate citations ⊆ supplied sources
        API->>PG: store message, citations, usage, retrieval trace
        API-->>U: event: citations · event: done
    end
```

## 5. Multi-tenancy model

```
Organization ─┬─ User (org role: owner | admin | member)
              └─ Workspace ─┬─ WorkspaceMembership(user, role: admin | editor | viewer)
                            ├─ Collection
                            └─ Document (acl_mode: workspace | restricted)
                                  └─ DocumentPermission(user)   # only for restricted docs
```

A user can read a document iff they belong to its organisation, are a member of its
workspace, and either the document is `workspace`-visible or they hold an explicit
grant. This is computed in PostgreSQL into an `AccessScope` per request and enforced
at the index, hydration and (Phase 7) row-level-security layers — see
`07-security.md`.

## 6. Cross-cutting concerns

| Concern | Approach |
|---|---|
| Configuration | `pydantic-settings`, `NEXA_` env vars, fail-fast validation, stricter rules in staging/prod (implemented in Phase 1). |
| Errors | Single JSON envelope `{error:{code,message,details,request_id}}`; unexpected errors never leak internals (implemented). |
| Logging | structlog JSON, request id bound via contextvars, secret-key redaction (implemented). |
| Health | `/health/live` (no deps) and `/health/ready` (Postgres, Redis, Qdrant concurrently with timeout) (implemented). |
| Metrics | Prometheus `/metrics` on API and workers (Phase 8). |
| LLM tracing | Langfuse spans per pipeline stage incl. tokens/cost (Phase 4). |
| Idempotency | Deterministic chunk/point ids, unique `(document_id, version)` jobs, `Idempotency-Key` header on uploads. |
| Migrations | Alembic, forward-only in production, run as a one-off task before rollout (Phase 2). |
