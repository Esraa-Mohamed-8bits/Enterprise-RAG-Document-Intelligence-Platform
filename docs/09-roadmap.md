# 09 — Development Roadmap

Each phase ends with its exit criteria verified by automated tests (or, for
documentation, review). Later phases may not break earlier tests.

| Phase | Scope | Exit criteria |
|---|---|---|
| **1. Requirements & architecture** ✅ | Requirements, architecture, ADRs, schema, API contracts, pipeline designs, security & eval plans, costs. Runnable backend skeleton: config with fail-fast secret validation, structured logging with redaction, error envelope, request ids, security headers, liveness/readiness checks, domain `AccessScope`, ports; Docker Compose; CI | Unit tests + strict mypy + ruff green; readiness verified against real Postgres/Redis; DDL applied cleanly to PostgreSQL 16 |
| **2. Backend & database** ✅ | SQLAlchemy models + Alembic for `03-database-schema.md`; auth (argon2id, JWT, refresh rotation); org/users/workspaces/collections/memberships CRUD; RBAC service; rate limiting; audit log | API tests for every endpoint incl. 401/403/404 paths; migration up/down test; refresh-reuse detection test |
| **3. Document ingestion** ✅ | Upload validation, storage adapters (local/S3), Celery workers, extractors (PDF/DOCX/TXT/MD/CSV + OCR), cleaning, chunking, metadata, embeddings, Qdrant adapter, status SSE, deletion & reindex, reconciler | Parsing tests on fixture files (incl. corrupt, encrypted, scanned, zip-bomb); chunking property tests (coverage, overlap, page mapping); idempotency (job run twice ⇒ same points); crash-recovery test; ingestion throughput benchmark recorded |
| **4. Retrieval & advanced RAG** ✅ | Dense/BM25/hybrid, filters, condensation, multi-query, reranker, compression, sufficiency gate, LLM adapter (Anthropic) + fake, answer generation with citation validation, SSE chat, conversations, summarise and extract. *Moved:* comparison and question generation → Phase 5; Langfuse tracing → Phase 8 (retrieval traces and usage events are in place) | Retrieval unit tests with in-memory index; citation validator tests (fabricated ids/quotes removed); injection-framing tests; streaming API tests |
| **5. Evaluation framework** ✅ | Document comparison and question generation; synthetic dataset v1 (35 documents, 128 questions); span-based metrics; bootstrap CIs and paired permutation tests; isolated per-variant indexes; experiment runner and report generator; retrieval, embedding and chunking experiments; defaults confirmed, reranker-context bug fixed, GraphRAG deferred ([report](evaluation-report.md)). *Not done:* generation results (no API key; runner refuses fake-LLM output), judge validation, RAGAS (replaced by deterministic citation metrics), dataset of 200–300 questions → dataset v2 | Metric unit tests vs hand-computed values ✅; reproducibility test ✅; evaluation report generated from stored runs ✅ |
| **6. Frontend** | Auth, dashboard, document library, uploads with progress, chat with streaming + citation viewer + source preview, search & history, workspace management, usage analytics; responsive | Component tests (Vitest + Testing Library), Playwright E2E for core flows, axe accessibility checks |
| **7. Security & testing** | Tenant isolation suite, RLS, OIDC SSO, red-team injection set, upload fuzzing, dependency & container scanning (pip-audit, Trivy), load tests (Locust), failure-recovery tests (kill worker/Qdrant/Redis mid-flight) | Isolation suite 100 % pass; load-test report vs NFR targets; no high/critical vulns |
| **8. Deployment & monitoring** | Production images, IaC (Terraform) for AWS, GitHub Actions deploy via OIDC, Prometheus metrics, Grafana dashboards, alerts, backups/restore drill | Staging deploy from CI; restore drill documented; dashboards for latency, errors, ingestion lag, token spend |
| **9. Documentation & demo** | README, architecture diagrams, API docs, install/deploy guides, evaluation report, demo script & seed data | Fresh-clone install following docs succeeds; demo script runs end-to-end |

## Dependencies between phases
2 → 3 (documents need tenancy/auth) → 4 (retrieval needs indexed chunks) → 5 (evaluation
needs the pipeline). Phase 6 can start after Phase 4's API contracts are live (mock
server from OpenAPI before that). Phase 7 isolation tests are written incrementally from
Phase 3 onward and consolidated in Phase 7.
