# 00 — Requirements Analysis

## 1. Problem statement

Organisations hold knowledge in thousands of PDFs, Word files, spreadsheets and
text exports. Keyword search misses paraphrases; generic chatbots hallucinate and
cannot say *where* an answer came from; naive "chat with a PDF" tools ignore who is
allowed to see what. NexaDocs AI is a multi-tenant document intelligence platform
that answers questions **only from documents the asking user is authorised to
read**, shows the exact evidence, says when the evidence is insufficient, and
measures its own retrieval and answer quality.

## 2. Actors

| Actor | Description |
|---|---|
| Org owner / admin | Manages the organisation, users, workspaces, billing/usage visibility. |
| Workspace admin | Manages members and collections of one workspace. |
| Editor | Uploads, organises, deletes documents in a workspace. |
| Viewer | Searches and asks questions over documents they can read. |
| Evaluator (internal) | Runs evaluation suites and compares pipeline configurations. |
| Background worker | Processes uploads; never acts on behalf of an end user without a job record. |

## 3. Functional requirements

IDs are referenced by tests and the roadmap.

### Documents & ingestion
- **FR-1** Upload PDF, DOCX, TXT, MD, CSV (v1). HTML/PPTX/XLSX are planned extensions behind the same extractor interface.
- **FR-2** Validate uploads by size, extension allowlist **and** magic-byte sniffing; reject corrupted/encrypted/oversized files with a clear error code.
- **FR-3** Store originals in object storage (local FS in dev, S3 in AWS) under server-generated keys.
- **FR-4** Extract text with page numbers and section headings; OCR scanned PDF pages.
- **FR-5** Chunk with configurable size/overlap; every chunk keeps page range, section path, character offsets.
- **FR-6** Detect duplicates (SHA-256 of bytes, per workspace) and never re-process identical content.
- **FR-7** Process asynchronously; expose status (`uploaded → queued → processing → indexed | failed`) and progress stage.
- **FR-8** Delete a document and remove all derived data (chunks, vectors, cached previews).
- **FR-9** Re-index a document (new parser/chunker/embedding model) without downtime for readers.
- **FR-10** Organise documents into workspaces → collections, with tags and metadata.

### Retrieval & answering
- **FR-11** Semantic search across all accessible documents, filterable by collection, document, type, tag, date.
- **FR-12** Retrieval strategies: dense, BM25, hybrid (RRF / weighted), metadata filtering, query rewriting, multi-query, cross-encoder reranking, context compression — each switchable via configuration.
- **FR-13** Question answering grounded in retrieved evidence with inline citations (`[S1]`) resolving to document, page range and excerpt.
- **FR-14** Explicit "insufficient information" outcome instead of guessing.
- **FR-15** Surface conflicting evidence between documents rather than silently picking one.
- **FR-16** Separate quoted evidence from generated explanation in the response.
- **FR-17** Multi-turn conversations with memory (follow-up questions resolved against history).
- **FR-18** Streaming answers (SSE).
- **FR-19** Document summarisation, document comparison, question generation, structured extraction (user-defined JSON schema).
- **FR-20** Search history and conversation history per user.

### Administration & analytics
- **FR-21** Usage analytics: queries, tokens, cost, latency per workspace/user.
- **FR-22** Audit log of security-relevant actions (login, permission change, upload, delete, export).

### Evaluation
- **FR-23** Versioned, reproducible evaluation dataset with gold evidence spans.
- **FR-24** Retrieval metrics (Recall@K, Precision@K, MRR, nDCG) and generation metrics (faithfulness, answer relevance, context relevance, citation correctness, hallucination rate) plus latency, tokens and cost.
- **FR-25** Experiment runner comparing embedding models, chunking strategies, vector vs hybrid, rerank vs none; results stored with config + git SHA.

## 4. Non-functional requirements

| ID | Category | Requirement (initial target — to be validated by load tests, not assumed) |
|---|---|---|
| NFR-1 | Security | Zero cross-tenant / unauthorised retrieval; enforced at ≥3 independent layers and covered by automated tests. |
| NFR-2 | Security | Document content is untrusted data, never instructions; the answering model has no tools or side effects. |
| NFR-3 | Security | No hardcoded credentials; secrets only from environment / AWS Secrets Manager; secrets never logged. |
| NFR-4 | Latency | Search p95 < 800 ms; time-to-first-token for answers p95 < 3 s at 20 concurrent users on reference hardware. |
| NFR-5 | Throughput | Ingest ≥ 200 pages/min per CPU worker for digital PDFs (OCR pages are much slower and measured separately). |
| NFR-6 | Scale | 1M chunks per deployment in v1 with a documented path to 50M+ (Qdrant sharding). |
| NFR-7 | Reliability | Ingestion jobs idempotent and retryable; worker crash never leaves a half-indexed document visible. |
| NFR-8 | Observability | Structured JSON logs with request IDs; metrics (Prometheus); LLM traces (Langfuse). |
| NFR-9 | Portability | Whole stack runs locally via Docker Compose; LLM/embedding/vector providers swappable via ports. |
| NFR-10 | Accessibility | Frontend meets WCAG 2.1 AA for core flows; responsive down to 360 px. |
| NFR-11 | Cost | Cost per answered question tracked per request and reported; budget alerts per org. |
| NFR-12 | Data lifecycle | Deleted documents purged from all stores within 5 minutes; backups follow retention policy. |

## 5. Out of scope for v1 (explicit)

- Real-time collaborative editing of documents.
- Autonomous multi-agent systems (rejected as unnecessary — see ADR-009 in `02-technology-decisions.md`).
- Fine-tuning LLMs. Embedding/reranker fine-tuning is considered only if evaluation shows a domain gap.
- SSO/SCIM provisioning (designed for, delivered in Phase 7 as OIDC; SCIM later).

## 6. Key risks

| Risk | Mitigation |
|---|---|
| Cross-tenant leakage through the vector index | Mandatory scope filter in the index adapter + SQL re-check on hydration + isolation test suite (see `07-security.md`). |
| Prompt injection inside uploaded documents | Untrusted-data framing, no tool access for the answer model, output sanitisation, citation validation. |
| Hallucinated citations | Citations are IDs of supplied sources only; validated server-side; unsupported claims flagged. |
| OCR quality on poor scans | Per-page OCR confidence stored; low-confidence pages flagged in the UI. |
| Evaluation that flatters the system | Gold labels written before tuning; held-out test split; LLM-judge validated against human labels; all numbers generated by scripts. |
| Cost overrun from LLM usage | Token accounting per request, per-org budgets, caching of the static prompt prefix, configurable effort level. |
