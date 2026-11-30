# 05 — Document Ingestion Pipeline

```
Upload → Validation → File storage → Text extraction (+OCR) → Cleaning → Chunking
       → Metadata extraction → Embedding → Vector indexing → Activation
```

## 1. Stages

### 1.1 Upload (API process)
- Streamed to a temp file in 1 MiB blocks; aborts with `413` as soon as
  `NEXA_MAX_UPLOAD_MB` is exceeded (never buffers whole files in memory).
- SHA-256 computed while streaming.
- `Idempotency-Key` makes client retries safe.

### 1.2 Validation (API process, cheap checks only)
| Check | Rule |
|---|---|
| Extension allowlist | `.pdf .docx .txt .md .csv` |
| Magic bytes | PDF `%PDF-`; DOCX = ZIP containing `[Content_Types].xml` + `word/document.xml`; text/CSV must decode as UTF-8 (BOM tolerated) or a detected legacy encoding and contain no NUL bytes |
| Consistency | sniffed type must match extension, else `415` |
| ZIP bombs (DOCX) | total uncompressed size ≤ 20× compressed and ≤ 200 MB; entry count ≤ 10 000 |
| Encrypted PDF | rejected with `error_code=encrypted_pdf` (no password handling in v1) |
| Duplicate | `(workspace_id, sha256)` live match → `409` with `duplicate_of` |

Deep parsing never happens in the API process: a malicious file can only crash or
stall a worker, which runs with time and memory limits.

### 1.3 File storage
Key: `{org_id}/{document_id}/v{version}/original` — the user's filename is metadata
only, never part of a path. S3 bucket is private, Block Public Access on, SSE-KMS,
versioning on, lifecycle rule for non-current versions.

### 1.4 Extraction (worker, `ingest` queue)
| Format | Extractor | Structure preserved |
|---|---|---|
| PDF (digital) | pypdf text per page; pdfplumber for table regions | page numbers; headings inferred from font size/bold where available |
| PDF (scanned) | per page: if extracted text < 25 chars and the page has image content → rasterise (pypdfium2, 300 dpi) → Tesseract | page numbers, OCR confidence per page (`ocr` queue) |
| DOCX | python-docx paragraphs + tables in body order | heading styles → `section_path`; tables → Markdown |
| TXT/MD | decoded text; Markdown headings → `section_path` | pseudo-pages of ~3 000 chars for citation granularity |
| CSV | csv with dialect sniffing | rows grouped into chunks with the header repeated in every chunk |

Output: a list of `Block(text, page, section_path, kind=paragraph|table|heading, char_span)`.

### 1.5 Cleaning
Unicode NFKC normalisation; de-hyphenation across line breaks; whitespace collapse;
removal of repeated headers/footers (lines recurring on > 50 % of pages); control
characters stripped. Cleaning never changes page assignment.

### 1.6 Chunking
- **Default: structure-aware recursive chunking** by tokens of the *embedding model's*
  tokenizer: split on section boundaries first, then paragraphs, then sentences,
  packing up to `NEXA_CHUNK_SIZE_TOKENS` (512) with `NEXA_CHUNK_OVERLAP_TOKENS` (64).
- Tables are kept whole when they fit, otherwise split by rows with the header repeated.
- Each chunk records `page_start/page_end`, `section_path`, `char_start/char_end` in
  the cleaned document text (used for highlighting in the citation viewer).
- The heading path is prepended to the **embedded** text ("Contract > 8. Termination: …")
  but not to the stored display text.
- Strategies compared in evaluation: fixed 256/512/1024 tokens, recursive
  structure-aware, sentence-window, semantic (embedding-breakpoint) chunking.
- Chunk ids are deterministic: `uuid5(NAMESPACE, f"{document_id}:{version}:{chunk_index}")`,
  so re-running a job upserts the same points instead of duplicating them.

### 1.7 Metadata extraction
From file properties (PDF info dict, DOCX core properties): title, author, created/
modified dates; language detection; page count. Optional LLM-based metadata (document
type, parties, effective date) is a Phase 5 feature, stored in `documents.metadata` and
filterable, and is evaluated before being enabled by default.

### 1.8 Prompt-injection screening (informational)
Heuristic patterns ("ignore previous instructions", role-play markers, hidden
Unicode tag characters, zero-width runs) set `chunks.injection_flags`. This is
**not** the defence (see `07-security.md`); it gives admins visibility and lets the
UI mark suspicious passages. Invisible Unicode tag/zero-width characters are removed.

### 1.9 Embedding
Batches of 64 chunks through the `EmbeddingModel` port (sentence-transformers,
normalised vectors). BM25 sparse vectors are computed with the same tokenisation used
at query time. Model id stored on every chunk.

### 1.10 Indexing & activation
1. `INSERT` chunks for version N (unique constraint protects against double insert).
2. Upsert Qdrant points (deterministic ids, `wait=true`).
3. In **one transaction**: `documents.current_version = N, status='indexed'`; job `succeeded`.
4. Enqueue cleanup of version N-1 points/rows (re-index case).

Retrieval only returns chunks whose `document_version = documents.current_version`
(hydration join), so readers switch atomically from old to new version.

## 2. State machine

```mermaid
stateDiagram-v2
    [*] --> uploaded
    uploaded --> queued: stored + job created
    queued --> processing: worker claims job
    processing --> indexed: activation commit
    processing --> queued: retryable error (attempt < 3, backoff)
    processing --> failed: permanent error / attempts exhausted
    failed --> queued: user retries / reindex
    indexed --> queued: reindex (new version)
    indexed --> deleting: delete requested
    failed --> deleting: delete requested
    deleting --> [*]: purge complete
```

## 3. Failure handling

| Failure | Classification | Behaviour |
|---|---|---|
| Corrupted / unparsable file | permanent | `failed`, `error_code=corrupt_file`, user-visible message |
| Encrypted PDF | permanent | `failed`, `encrypted_pdf` |
| No extractable text after OCR | permanent | `failed`, `no_text` |
| Worker killed / OOM | retryable | `acks_late` → redelivered; idempotent ids make re-run safe |
| Qdrant / S3 / DB transient error | retryable | exponential backoff (10 s, 60 s, 300 s) |
| Parser timeout (per file, default 300 s; OCR per page 60 s) | permanent after retries | `failed`, `timeout` |

A periodic **reconciler** (Celery beat) finds jobs stuck in `running` past their
deadline, re-queues them, and cross-checks Qdrant point counts against `chunks` for
recently changed documents.

## 4. Deletion

`DELETE /documents/{id}` → `status=deleting`, `deleted_at=now()` (immediately invisible
to retrieval and listings) → purge task: delete Qdrant points by `document_id` filter,
delete chunk rows, delete all S3 object versions, write audit event. Citations keep
their stored quote but lose the chunk link (`ON DELETE SET NULL`).

## 5. Duplicate & repeated-processing avoidance
- Byte-identical upload in the same workspace → `409` (no processing).
- Same file in a different workspace is a separate document (different ACL domain); an
  embedding cache keyed by `(content_hash, embedding_model)` avoids recomputing vectors.
- One job per `(document_id, version)` (DB unique constraint); workers claim jobs with
  `SELECT … FOR UPDATE SKIP LOCKED`, so a redelivered task for a finished job is a no-op.
