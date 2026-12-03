# 02 — Technology Comparison & Decisions (ADRs)

Each decision lists the options compared, the choice, and what would make us revisit
it. "Revisit" triggers are measurable where possible. Where a choice depends on
retrieval quality (embedding model, chunking, hybrid weights) the decision here is
only the **starting default**; the evaluation framework (`08-evaluation-plan.md`)
decides the final configuration.

---

## ADR-001 — API framework: FastAPI

| Option | Pros | Cons |
|---|---|---|
| **FastAPI** | Async, Pydantic-native validation, OpenAPI generated, SSE/streaming easy, large ecosystem | Fewer batteries (auth, admin) than Django |
| Django + DRF | Batteries included, mature admin/ORM | Sync-first; async ORM partial; heavier for an API-only service |
| Litestar | Fast, good DI | Smaller ecosystem / hiring pool |

**Decision:** FastAPI + Pydantic v2 (mandated by the brief and the best fit for an async, streaming, typed API).

## ADR-002 — Relational store: PostgreSQL 16 + SQLAlchemy 2 (async) + Alembic

PostgreSQL is the **source of truth** for tenants, ACLs, documents, chunk text,
conversations, usage and audit. SQLAlchemy 2.0 async with asyncpg; Alembic for
migrations. Postgres row-level security is available as a defence-in-depth layer.
Managed option on AWS: RDS / Aurora PostgreSQL.

## ADR-003 — Vector store: **Qdrant** (pgvector as the documented alternative)

| Criterion | Qdrant | pgvector (in Postgres) | OpenSearch | Pinecone |
|---|---|---|---|---|
| Licence / hosting | Apache-2.0; self-host or Qdrant Cloud | PostgreSQL licence; available on RDS/Aurora | Apache-2.0; AWS managed | Proprietary SaaS only |
| Dense ANN | HNSW, quantisation, filtered search planner | HNSW/IVFFlat; filtered recall needs iterative scans (0.8+) | HNSW (k-NN plugin) | Yes |
| **True BM25 keyword search** | Sparse vectors + server-side IDF modifier | No (Postgres FTS `ts_rank` is not BM25; BM25 needs extensions such as ParadeDB which RDS does not offer) | Yes (native BM25) | Sparse vectors, no server-side IDF |
| Hybrid fusion | Native (Query API: prefetch + RRF) | Hand-written SQL | Native | Client-side |
| Multi-tenancy | Payload index flagged `is_tenant`, per-tenant HNSW optimisations | Native SQL joins with ACL tables (strongest consistency) | Index/filters | Namespaces |
| Ops footprint | +1 stateful service | None extra | Heavy (JVM cluster) | None, but data leaves our VPC |

**Decision:** Qdrant for dense + sparse(BM25) retrieval with native RRF hybrid queries.
The deciding factors are true BM25 without unsupported Postgres extensions, native
hybrid fusion, and independent scaling of the vector tier.

**Consequences / mitigations:**
- ACLs live in Postgres, so every Qdrant point carries `org_id`, `workspace_id`,
  `document_id`, `restricted` in its payload and **every** query is built by one
  adapter that injects the `AccessScope` filter (no other code path may query Qdrant).
- Retrieved points are re-checked against Postgres during hydration (chunk text is
  read from Postgres, joined to `documents` with the access predicate).
- BM25 IDF statistics are collection-wide, i.e. computed across tenants. This leaks no
  content, but term statistics of other tenants influence scores. If a customer
  requires strict statistical isolation, use a dedicated collection per org (supported
  by the adapter via a `collection_per_org` setting).
- `VectorIndex` is a port; a pgvector adapter remains viable for small deployments
  that want one datastore, and will be benchmarked in the evaluation phase.

**Versions:** server `qdrant/qdrant:v1.20.2` with `qdrant-client` 1.20.x. The client
refuses to vouch for servers more than one minor version apart, so both are pinned
together.

**Revisit if:** operating Qdrant proves costly relative to scale, or evaluation shows
Postgres FTS hybrid is within noise of BM25 hybrid on our dataset.

## ADR-004 — Embeddings: Hugging Face models, local inference via fastembed (ONNX)

Starting default: **`BAAI/bge-small-en-v1.5`** (384-d, MIT), which is fast on CPU and
strong for its size.

*Revised in Phase 3:* models run through **fastembed** (ONNX Runtime), not
sentence-transformers. It runs the same Hugging Face models without PyTorch, which keeps
the worker image far smaller. It also provides `Qdrant/bm25` sparse vectors, so dense
and keyword encoding share one dependency. Token counting for chunking uses the model's
own Hugging Face tokenizer (`tokenizers`). Candidates benchmarked in Phase 5 (all
available in fastembed unless noted):

| Model | Dim | Notes |
|---|---|---|
| BAAI/bge-small-en-v1.5 | 384 | Default; CPU-friendly |
| BAAI/bge-base-en-v1.5 | 768 | Higher quality, ~3× slower |
| nomic-ai/nomic-embed-text-v1.5 | 768 | Long context; task prefixes |
| BAAI/bge-m3 | 1024 | Multilingual, long context; GPU recommended |

Local inference means document text is not sent to a third party for embedding and
there is no per-token embedding cost. The `EmbeddingModel` port has separate
`embed_query`/`embed_documents` because these models use different prefixes. The
embedding model id is stored per chunk and per Qdrant collection; changing it
triggers a re-index into a new collection (blue/green), never mixing vector spaces.

*Phase 5 result* ([evaluation report](evaluation-report.md)): **bge-small stays the
default.** In dense-only retrieval on the dev split, bge-base-en-v1.5 had the same
Recall@5 and a higher MRR@10 (+0.068) that was not significant (p = 0.17), at about 1.5×
the search latency; `sentence-transformers/all-MiniLM-L6-v2` was clearly worse
(Recall@5 −0.271). nomic-embed and bge-m3 were not run. Revisit bge-base on a larger,
less lexically biased dataset.

## ADR-005 — Reranking: cross-encoder

*Revised in Phase 4 after measurement* ([benchmarks/reranking.md](benchmarks/reranking.md)).
On a 4-vCPU CPU, reranking 30 passages took about 1.1 s with
`Xenova/ms-marco-MiniLM-L-6-v2` and about 7.1 s with `BAAI/bge-reranker-base`. Both
put the right passage first on the sanity check.

Default: **MiniLM-L-6** (via fastembed/ONNX), reranking the fused top **20**
(`NEXA_RERANK_CANDIDATES`) down to top-k (8). `bge-reranker-base` and
`bge-reranker-v2-m3` (multilingual) remain options for the Phase 5 quality comparison.
Even MiniLM does not meet the 800 ms search target on this CPU, so that target needs
a GPU, fewer candidates or shorter passages; the Phase 7 load tests will decide.
Whether reranking is worth its latency at all is an explicit experiment.

*Phase 5 result* ([evaluation report](evaluation-report.md)): **reranking stays on, with
MiniLM-L-6.** The evaluation first showed reranking *lowering* Recall@5 (0.957 → 0.763):
the cross-encoder was scoring bare chunk text, so identical clauses in different
contracts looked the same. It now scores `"<title>: <section path>\n<text>"`. After the
fix, reranking is tied with fusion alone on recall but has the best MRR@10 among the
CPU-cheap options, and it is the only cheap signal for abstention (top-score AUC 0.852
on test vs 0.64 for fused scores). bge-reranker-base is not significantly better on
retrieval and about 6× slower; its better abstention AUC (0.921) makes it the candidate
for GPU deployment. The sufficiency-gate threshold is not yet calibratable (too few
unanswerable questions), so `NEXA_MIN_RERANK_SCORE` stays unset.

## ADR-006 — LLM provider: Anthropic Claude behind an `LLMProvider` port

- Default model: **`claude-opus-5-5`**, via the official `anthropic` Python SDK, streaming.
- All model ids are configuration (`NEXA_LLM_MODEL`), never hardcoded in business logic.
- The port allows adding other providers (e.g. Amazon Bedrock for data-residency
  requirements, which offers Claude via the SDK's Bedrock client) without touching
  the pipeline. A deterministic `fake` provider exists for tests/offline dev and is
  rejected by config validation in staging/production.
- We use our own source-id citation scheme (`[S1]`) with server-side validation rather
  than relying on any single provider's citation feature, so the citation contract is
  provider-independent and testable.
- Using a cheaper model for auxiliary steps (query condensation, LLM-as-judge) is an
  option to evaluate, not a default; it is decided by measured quality per step.
- *As implemented (Phase 4):*
  - Every call streams.
  - Thinking is always on for this model; depth is set with `output_config.effort`
    (`NEXA_LLM_EFFORT`, default `medium`). No sampling parameters are sent.
  - Answers use structured outputs (`output_config.format` with a JSON schema).
  - The static system prompt is marked cacheable.
  - **Server-side refusal fallbacks** (beta `server-side-fallback-2026-07-01`,
    `fallbacks: "default"`) are on by default (`NEXA_LLM_REFUSAL_FALLBACK`). If the
    model declines, the API re-runs the request on a fallback model in the same call,
    and the adapter discards the declined partial output.
  - Errors are classified as retryable by status code (408/409/429/5xx, including 529).
  - The adapter is tested against the real SDK with a mocked HTTP transport. No live
    API call has been made from this repository's tests (there was no key in the
    development environment).

## ADR-007 — Orchestration: plain Python pipeline (LangGraph not adopted)

| Option | Verdict |
|---|---|
| LangChain end-to-end | Rejected as the core: abstractions change frequently and hide the exact prompts/filters we must audit for security and evaluation. |
| LlamaIndex end-to-end | Good ingestion/indexing helpers, but same concern; its retrievers would bypass our mandatory-scope `VectorIndex` adapter. |
| **Own pipeline (ports) + LangGraph for stateful chat** | Retrieval stages are small, explicit, typed functions that are easy to test and benchmark. LangGraph is used where state + branching genuinely exist: condense → retrieve → sufficiency check → (one rewrite-and-retry | answer | abstain), with checkpointed conversation state. |

Selected LangChain utilities (e.g. text splitters) may be used inside adapters when
they save real work; they never own security-relevant logic.

*Revised in Phase 4:* **LangGraph was not adopted.** The implemented chat workflow is:
condense → retrieve → gate → (one rewrite-and-retry) → answer or abstain → validate.
That is a linear flow with one bounded retry and no tool calls, no human-in-the-loop
pauses and no long-running state that needs checkpointing. Conversation state already
lives in PostgreSQL (`conversations`, `messages`). In code it is an explicit async
generator (`app/answering/service.py`) of about 250 lines, tested end to end. LangGraph
would add a dependency and a layer of indirection between us and the exact prompts and
filters we audit, without any measured benefit.

**Revisit if** the workflow gains tool use, multi-step plans, human approval steps or
durable resumable runs. Those are LangGraph's strengths.

## ADR-008 — Background jobs: Celery + Redis

| Option | Pros | Cons |
|---|---|---|
| **Celery** | Mature; retries with backoff, `acks_late`, rate limits, beat scheduler, Prometheus exporters | Heavier config |
| RQ | Simple | Fewer reliability controls |
| Arq | Async-native | Small ecosystem; our work is CPU-bound anyway |
| Dramatiq | Clean API | LGPL; smaller ecosystem |

**Decision:** Celery with a Redis broker, `acks_late=True`, `task_reject_on_worker_lost=True`
and idempotent tasks keyed by `ingestion_job.id`. There are two queues: `ingest`, and
`maintenance` for purges and the reconciler. OCR currently runs inside the ingestion
task, because a document cannot be classified as scanned before it is parsed. A separate
OCR queue is the planned next step if scanned-heavy workloads starve digital ones
(see `benchmarks/ingestion.md`). Revisit with SQS as broker on AWS if Redis
durability becomes a concern.

## ADR-009 — No multi-agent system

The workload is retrieval + a single grounded generation step. Multi-agent designs
would add latency, cost and non-determinism, and make evaluation harder, without a
measured benefit. Features such as comparison or extraction are deterministic
pipelines over the same retrieval layer.

## ADR-010 — Document parsing stack

| Need | Choice | Why / rejected alternatives |
|---|---|---|
| Digital PDF text | `pypdf` (BSD); outline/bookmarks → section paths | PyMuPDF is faster but AGPL-3.0, which is unsuitable for a closed enterprise product without a commercial licence. `pdfplumber` table extraction is not used yet (see 05 §10). |
| Scanned PDFs | Tesseract (Apache-2.0) via `pytesseract`, pages rasterised with `pypdfium2` (Apache/BSD) | Cloud OCR (Textract) is an optional adapter for higher accuracy. |
| DOCX | `python-docx` (MIT) — headings → section paths | |
| CSV | stdlib `csv` with dialect sniffing; rows grouped into chunks with header repeated | |
| Layout-heavy docs | Docling (MIT) as an optional extractor, evaluated in Phase 5 | Heavier dependency footprint. |

## ADR-011 — Object storage: S3 (prod) / local filesystem (dev)

`ObjectStorage` port with a local-FS adapter for development and an S3 adapter with
SSE-KMS for AWS. MinIO was not chosen for dev because its community distribution
model changed (AGPL, source-only releases) and a filesystem adapter is simpler.

## ADR-012 — Authentication

v1: first-party email/password (argon2id) issuing short-lived JWT access tokens (15 min)
and rotating refresh tokens (httpOnly, Secure, SameSite=Strict cookie, reuse detection).
Phase 7 adds OIDC (Okta / Entra ID / Cognito) for SSO. Authorisation is always our own
RBAC, regardless of identity provider.

## ADR-013 — Observability

| Need | Choice | Alternatives |
|---|---|---|
| LLM tracing | **Langfuse** (MIT core, self-hostable → traces with document excerpts stay in our infrastructure). *Deferred to Phase 8.* Phase 4 records per-request retrieval traces (queries, config, candidate ranks, per-stage timings) in `retrieval_traces` and per-call tokens/cost in `usage_events`, which cover evaluation and cost analytics without an extra service. | LangSmith (proprietary SaaS; self-hosting is an enterprise offering) |
| Metrics | Prometheus client + Grafana dashboards | CloudWatch (used for infra metrics on AWS) |
| Logs | structlog JSON → stdout → CloudWatch Logs | |

## ADR-014 — Frontend

Vite + React + TypeScript + Tailwind CSS, TanStack Query for server state, React
Router, SSE via `fetch` streaming. Next.js was rejected: no SEO/SSR need for an
authenticated app, and a static SPA deploys simply to S3 + CloudFront.

## ADR-015 — Deployment target on AWS

ECS on Fargate for API and workers (no cluster management), RDS PostgreSQL Multi-AZ,
ElastiCache Redis, S3 + KMS, Qdrant on EC2 with EBS (or Qdrant Cloud in the same
region via PrivateLink), ALB + WAF, Secrets Manager, CloudFront for the SPA. EKS is
the upgrade path if GPU inference or many services appear. Details in `10-costs-and-infrastructure.md`.
