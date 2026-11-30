# 05 — Document Ingestion Pipeline

> Status: **implemented in Phase 3.** This document describes the code as built
> (`backend/app/ingestion/`, `backend/app/services/documents.py`, `backend/app/workers/`).
> Measured throughput: [benchmarks/ingestion.md](benchmarks/ingestion.md).

```
Upload → Validation → File storage → Text extraction (+OCR) → Cleaning → Chunking
       → Metadata → Embedding (dense + BM25) → Chunk rows → Vector index → Activation
```

## 1. Where each step runs

| Step | Process | Why |
|---|---|---|
| Upload, size limit, hashing, cheap validation, dedupe, storage, job creation | API | Fast checks only; the client gets `202` immediately |
| Parsing, OCR, cleaning, chunking, embedding, indexing | Celery worker (`ingest` queue) | CPU-heavy and exposed to malicious files; workers run with soft/hard time limits and can crash without affecting the API |
| Purge after delete, reconciler | Celery worker (`maintenance` queue) / beat | Never blocks ingestion |

The API image does not contain parsers, OCR or ML libraries at all (verified in CI by
importing them from the API image, which must fail).

## 2. Upload & validation (API)

- A body-size middleware rejects requests whose `Content-Length` exceeds
  `NEXA_MAX_UPLOAD_MB` + 1 MB with `413` *before* the body is read (1 MB for every other
  route). Bodies without a length are counted while streaming.
- The file is copied to a private temp file in 1 MiB blocks while computing SHA-256
  and enforcing the size cap again.
- Validation (`app/ingestion/validation.py`):

| Check | Rule | Result |
|---|---|---|
| Extension allowlist | `.pdf .docx .txt .text .md .markdown .csv` | `415 unsupported_type` |
| Magic bytes | `%PDF-` within the first 1 KB; DOCX = ZIP with `[Content_Types].xml` and `word/document.xml`; text types must decode as UTF-8 (BOM tolerated) or Windows-1252 and contain no NUL bytes | `415` if content and extension disagree, `422 corrupt_file` if unreadable |
| ZIP bomb (DOCX) | ≤ 10 000 entries, ≤ `NEXA_DOCX_MAX_UNCOMPRESSED_MB` (200) expanded, compression ratio ≤ `NEXA_DOCX_MAX_COMPRESSION_RATIO` (100) | `422 archive_too_large` |
| Empty file | size 0 | `422 corrupt_file` |
| Duplicate | same SHA-256 already live in the workspace (also enforced by a partial unique index) | `409` with `details.duplicate_of` |

The display filename is reduced to a safe basename. Storage keys are generated server-side:
`{org_id}/{document_id}/original`. The user's filename is never part of a path.

The uploader automatically gets a `write` grant on the document, so they can manage its
access and keep access if it is restricted later.

## 3. Extraction (worker)

| Format | Library | Locations recorded |
|---|---|---|
| PDF (digital) | `pypdf` text per page | real page numbers; section path from the PDF outline (bookmarks): each page inherits the most recent outline entry |
| PDF (scanned) | page has < `NEXA_OCR_MIN_CHARS_PER_PAGE` (25) characters **and** an image → rasterised with `pypdfium2` at `NEXA_OCR_DPI` (300) → Tesseract (`pytesseract`) | page number, mean word confidence (0–1) stored per chunk |
| DOCX | `python-docx`, paragraphs and tables in body order | heading styles → section path; tables → Markdown. DOCX has no fixed pagination, so `page` is empty and citations use the section path |
| TXT / MD | stdlib | Markdown `#` headings → section path; pseudo-pages of ~3 000 characters |
| CSV | stdlib `csv` with dialect sniffing | each row becomes self-describing text (`column: value; ...`); pseudo-pages of 100 rows |

Encrypted PDFs that cannot be opened with an empty password fail with `encrypted_pdf`.
Unparsable files fail with `corrupt_file`. More than `NEXA_MAX_PDF_PAGES` (2 000) pages
fails with `too_many_pages`. All parser exceptions are converted into these stable codes.

## 4. Cleaning

Unicode NFKC normalisation and control-character removal. Lines are de-hyphenated only
between lowercase letters (`exam-\nple` → `example`, `ISO-\n9001` unchanged), and
whitespace is collapsed. Invisible characters (zero-width, bidi controls, Unicode "tag"
characters) are removed and counted, because they can hide instructions from human
readers.

Running headers and footers are removed conservatively. This applies only to paginated
input with one block per page and at least 3 pages, and only to pages with at least
3 lines. A line is removed only when it is the first or last line of the page and that
line (digits normalised) repeats on more than half of the pages. Body text is never
removed. Cleaning never changes a block's page.

## 5. Chunking (`app/ingestion/chunking.py`)

Structure-aware recursive chunking, sized with the **embedding model's own tokenizer**:

1. Blocks are joined into one document text. Every chunk is an exact slice of it
   (`text == doc[char_start:char_end]`), so highlights are exact.
2. Chunks never cross a section boundary.
3. Text is split into sentences. A sentence longer than the budget is split into word
   windows, and a "word" longer than the budget (e.g. base64) into character windows.
4. Sentences are packed greedily up to `NEXA_CHUNK_SIZE_TOKENS` (**448**). Each new chunk
   starts with trailing sentences of the previous one, up to `NEXA_CHUNK_OVERLAP_TOKENS`
   (64).
5. The section path, capped at `NEXA_HEADING_PREFIX_MAX_TOKENS` (48), is prepended to the
   text that is **embedded**, but not to the stored text. 448 + 48 stays within the
   512-token input of BERT-style models, so nothing is silently truncated.

These invariants are verified with property-based tests (Hypothesis). The tests generate
documents with mixed sentences, giant tokens and multiple sections and pages, using both
a simple counter and the real BGE tokenizer:
- exact slices;
- token budget respected;
- every non-whitespace character covered;
- overlap within budget, and chunks always progress;
- no section crossing;
- consistent page ranges.

## 6. Embedding & indexing

- Dense: `BAAI/bge-small-en-v1.5` via **fastembed** (ONNX Runtime, 384-d, normalised).
- Keyword: `Qdrant/bm25` sparse term-frequency vectors. **IDF is applied by Qdrant at
  query time**, so document vectors never need re-encoding as the corpus grows.
- Chunk ids are deterministic: `uuid5(namespace, "{document_id}:{version}:{chunk_index}")`.
  They are both the `chunks.id` primary key and the Qdrant point id, so re-running a job
  overwrites instead of duplicating.
- Qdrant stores vectors plus filter fields only (`org_id`, `workspace_id`, `document_id`,
  `document_version`, `collection_id`, `restricted`, `mime_type`, `tags`, pages). Chunk
  **text lives only in PostgreSQL**.
- One Qdrant collection per embedding model (`chunks__baai_bge_small_en_v1_5`). Changing
  the model indexes into a new collection; vector spaces are never mixed.

## 7. Job lifecycle and crash safety (`app/ingestion/pipeline.py`)

1. **Claim** (transaction, `SELECT … FOR UPDATE SKIP LOCKED`). The job is skipped if it
   is already finished, held by a live worker (lease `NEXA_JOB_LEASE_SECONDS`), its
   document is deleted, or a newer version superseded it. Attempts are capped at
   `NEXA_MAX_INGEST_ATTEMPTS` (3).
2. **Prepare** (in a worker thread): extract → clean → chunk → embed. No database writes.
3. **Store chunks**: delete-then-insert the rows for *this version* (idempotent).
4. **Upsert vectors** (idempotent ids).
5. **Activate** (one transaction, document row locked): set `current_version = N`,
   `status = indexed` and record metrics. If the document's ACL, collection or tags
   changed while the job ran, the current values are re-applied to the vectors first.
   If the document was deleted or superseded in the meantime, this version's vectors and
   rows are discarded instead.
6. **Clean up** older versions (best effort; they are already invisible).

A version becomes visible to retrieval only at step 5. A document being re-indexed stays
`indexed` and keeps serving the previous version until the new one activates.

| Failure | Behaviour | Test |
|---|---|---|
| Bad input (`corrupt_file`, `encrypted_pdf`, `no_text`, …) | job `failed`. The document becomes `failed` if it had no indexed version; otherwise it keeps serving the old one | `test_permanent_failure` |
| Infrastructure error (storage, Qdrant, DB) | job back to `queued`, Celery retries after 10 s / 60 s / 300 s; after the last attempt → `internal_error` | `test_crash_after_index_write_recovers_without_duplicates`, `test_attempts_are_capped` |
| Worker killed mid-job | job stays `running`; after the lease expires the reconciler re-queues it and the re-run produces exactly one copy | `test_killed_worker_is_recovered_after_lease_expiry` |
| Duplicate task delivery | finished job → no-op | `test_rerunning_a_finished_job_is_a_no_op` |
| Document deleted during processing | work discarded at activation | `test_deletion_during_processing_discards_the_work` |
| ACL changed during processing | applied to the new vectors at activation | `test_acl_change_while_processing_is_applied_at_activation` |
| Broker lost the message | reconciler re-enqueues jobs queued for > 10 min and purges stuck for > 5 min | `test_reconciler_requeues_lost_messages` |

Celery runs with `acks_late`, `reject_on_worker_lost`, `prefetch_multiplier=1`, a soft and
hard time limit (`NEXA_INGEST_TIMEOUT_SECONDS` + 60 s), and a broker visibility timeout
longer than the hard limit.

## 8. Deletion

`DELETE /documents/{id}` sets `status = deleting` and `deleted_at` in one transaction, so
the document is immediately invisible. It then enqueues a purge. The purge deletes, in
order: the Qdrant points (retrieval first), the chunk rows, every stored object (all S3
versions), and finally the document row. Jobs and grants cascade. The purge refuses to
touch a document that is not soft-deleted.

## 9. Status reporting

`GET /documents/{id}` includes the latest job (`job_status`, `stage`, `progress`, `attempt`,
`error_code`). `GET /documents/{id}/events` is a Server-Sent Events stream that emits
`status` events on every change and `done` when the job finishes (with keep-alive comments).

## 10. Known limitations

- Table structure is preserved for DOCX (as Markdown) but not for PDFs. PDF tables arrive
  as plain text lines (pdfplumber-based table extraction is a candidate for the evaluation
  phase).
- PDF section paths depend on the PDF having an outline. Font-based heading detection is
  not implemented.
- OCR runs inside the ingestion task. A very large scanned document occupies one worker
  slot for its whole duration (≈ 76 pages/min on the benchmark machine).
- Language detection is not implemented (`documents.language` stays empty).
