# 04 — API Contracts (v1)

Base path `/api/v1`. JSON over HTTPS; streaming via Server-Sent Events. The live
OpenAPI document is served at `/api/v1/openapi.json` (disabled in production unless
`NEXA_ENABLE_DOCS=true`). Status markers: ✅ implemented, ⏳ planned (phase).

## 1. Conventions

- **Auth:** `Authorization: Bearer <access JWT>`; refresh token in an httpOnly cookie
  (`/auth/refresh`). All endpoints except `health/*` and `auth/login|refresh` require auth.
- **Tenancy:** the organisation is always taken from the token, never from the URL or
  body. Workspace ids in paths are authorised against memberships on every call.
  Resources the caller cannot see return **404** (not 403) to avoid leaking existence.
- **Errors:** every non-2xx uses one envelope (✅ implemented):
  ```json
  {"error": {"code": "not_found", "message": "Document not found", "details": {}, "request_id": "9f1c..."}}
  ```
  Codes: `bad_request, validation_error, unauthenticated, forbidden, not_found, conflict,
  payload_too_large, unsupported_media_type, rate_limited, service_unavailable, internal_error`.
- **Request ids:** `X-Request-ID` accepted (if `[A-Za-z0-9._-]{8,128}`) or generated, and echoed (✅).
- **Pagination:** cursor-based: `?limit=50&cursor=<opaque>` → `{"items": [...], "next_cursor": "..."|null}`.
- **Idempotency:** `Idempotency-Key` header on `POST` uploads and message creation (24 h window, Redis).
- **Rate limits:** per user + route class (search, chat, upload); `429` with `Retry-After`;
  `X-RateLimit-Limit/Remaining/Reset` headers.
- **Timestamps:** RFC 3339 UTC. **IDs:** UUID strings.

## 2. Endpoint catalogue

### Health ✅ (Phase 1)
| Method | Path | Response |
|---|---|---|
| GET | `/health/live` | `200 {"status":"ok","version":"0.1.0"}` — no dependency access |
| GET | `/health/ready` | `200 {"status":"ready","checks":[{name,status,latency_ms,error}]}` or `503 {"status":"not_ready",...}`; errors expose only an exception class / `timeout`, never DSNs |

### Auth ✅ (Phase 2)
| Method | Path | Body → Response |
|---|---|---|
| POST | `/auth/login` | `{email, password}` → `{access_token, token_type:"bearer", expires_in}` + `Set-Cookie: nexa_refresh` (HttpOnly, SameSite=Strict, `Path=/api/v1/auth`, Secure when deployed). Wrong password, unknown email, locked and inactive accounts all return the **same** `401`. Rate-limited per account and per IP. |
| POST | `/auth/refresh` | cookie → new access token + rotated refresh cookie. Presenting an already-rotated token revokes the whole token family (`401`, audited as `auth.refresh_reuse_detected`). |
| POST | `/auth/logout` | revokes the refresh-token family, clears the cookie → `204` |
| GET | `/auth/me` | → `{id, email, full_name, org_role, org:{id,name,slug,created_at}, workspaces:[{id,name,role}]}` |
| POST | `/auth/change-password` | `{current_password, new_password}` → `204`; invalidates all access tokens (password-version claim) and refresh tokens |

Access tokens are HS256 JWTs (15 min) with `sub, org, typ, iss, aud, iat, nbf, exp, jti, pwv`. The user row is re-read on every request, so deactivation and role changes apply immediately.

### Organisation & users ✅ (Phase 2)
| Method | Path | Who | Notes |
|---|---|---|---|
| GET | `/org` | any member | the caller's organisation |
| GET | `/org/users` | org admin | `?limit&cursor&include_inactive&q` → `{items, next_cursor}` (keyset by email) |
| POST | `/org/users` | org admin | `{email, full_name, password, org_role}` → `201`; only owners may create admins/owners; `409` duplicate email; `422` password policy |
| PATCH | `/org/users/{id}` | org admin | `{full_name?, org_role?, is_active?}`; owners-only for admin/owner accounts; cannot change own role or deactivate self; an org always keeps ≥ 1 active owner |
| DELETE | `/org/users/{id}` | org admin | **deactivates** (never hard-deletes) and revokes all sessions → `200 UserOut` |
| GET | `/org/directory` | any member | `?q&limit` → `[{id, email, full_name}]` of active users (for adding workspace members) |
| GET | `/org/audit-log` | org admin | `?limit&cursor&action&actor_user_id` → newest first |

There is no public sign-up. The first organisation and owner are created with the CLI: `python -m app.cli bootstrap` (see README).

### Workspaces & collections ✅ (Phase 2)
| Method | Path | Required | Notes |
|---|---|---|---|
| GET | `/workspaces` | — | member workspaces (org admins: all), `?include_archived`; each with `my_role` and `permissions` |
| POST | `/workspaces` | org admin | creator becomes workspace admin; `409` duplicate name |
| GET | `/workspaces/{ws}` | visible | |
| PATCH | `/workspaces/{ws}` | manage | `{name?, description?, archived?}`; archived workspaces reject other edits until unarchived |
| DELETE | `/workspaces/{ws}` | manage | archives (`200 WorkspaceOut`) |
| GET | `/workspaces/{ws}/members` | visible | |
| POST | `/workspaces/{ws}/members` | manage | `{user_id, role}`; user must be an active member of the same org (`404` otherwise); `409` if already a member |
| PATCH / DELETE | `/workspaces/{ws}/members/{user_id}` | manage | the last workspace admin cannot be demoted or removed (`409`) |
| GET | `/workspaces/{ws}/collections` | read | |
| POST / PATCH | `/workspaces/{ws}/collections[/{id}]` | write | `{name, description?}`; `409` duplicate name in workspace |
| DELETE | `/workspaces/{ws}/collections/{id}` | manage | |

Permission model (`app/services/authz.py`): viewer = read; editor = read + write; workspace admin = read + write + manage. Org owners/admins get **manage on every workspace but not read**: managing a workspace does not grant access to its documents. Workspaces the caller cannot see return `404`. Writes to an archived workspace return `409`.

### Documents ✅ (Phase 3)
| Method | Path | Requires | Request → Response |
|---|---|---|---|
| POST | `/workspaces/{ws}/documents` | workspace write | `multipart/form-data`: `file`, optional `title`, `collection_id`, `tags` (repeatable), `acl_mode` (`workspace`\|`restricted`) → `202 DocumentOut` (status `queued`) · `409` duplicate (`details.duplicate_of`) · `413` too large · `415` unsupported or mismatched type · `422` corrupt / zip bomb / unknown collection (`details.error_code`) |
| GET | `/workspaces/{ws}/documents` | visible workspace | `?status&collection_id&tag&mime_type&q&limit&cursor` → `{items: DocumentOut[], next_cursor}`, newest first. Restricted documents appear only to grantees and workspace managers |
| GET | `/documents/{id}` | view | `DocumentOut` |
| PATCH | `/documents/{id}` | write (`acl_mode` needs manage_acl) | `{title?, collection_id? (null clears), tags?, acl_mode?}`; changes to ACL, collection or tags are written to the vector index **before** commit (`503` if the index is unreachable, and the change is rolled back) |
| DELETE | `/documents/{id}` | write | `202`; invisible immediately, purged asynchronously |
| POST | `/documents/{id}/reindex` | write | `202 DocumentOut` (new version job); `409` if a job is already queued/running. The previous version keeps serving until the new one activates |
| GET | `/documents/{id}/content` | read | `?page&limit&offset` → `{document_id, version, chunks:[{chunk_index, text, page_start, page_end, section_path, char_start, char_end, token_count, ocr_confidence, injection_flags}]}` |
| GET | `/documents/{id}/download` | read | S3: `302` to a 60-second presigned URL (SigV4, `Content-Disposition: attachment`). Local storage: the bytes, sent as `application/octet-stream` with `attachment`, `nosniff` and `no-store`. Audited |
| GET | `/documents/{id}/permissions` | manage_acl | `[{user_id, email, full_name, permission, granted_at}]` |
| PUT | `/documents/{id}/permissions/{user_id}` | manage_acl | `{permission: read\|write}`; the user must be an active workspace member (`422` otherwise) |
| DELETE | `/documents/{id}/permissions/{user_id}` | manage_acl | `204`; takes effect on the next request |
| GET | `/documents/{id}/events` | view | `text/event-stream`: `event: status` with `{status, processing, error_code}` on every change, then `event: done` (`event: gone` if access is lost) |

```jsonc
// DocumentOut
{
  "id": "uuid", "workspace_id": "uuid", "collection_id": "uuid|null",
  "title": "Q3 Supplier Agreement", "original_filename": "supplier.pdf",
  "mime_type": "application/pdf", "size_bytes": 482113, "page_count": 14,
  "status": "queued|processing|indexed|failed|deleting",
  "processing": {"job_status": "running", "version": 2, "stage": "index", "progress": 0.8, "attempt": 1, "error_code": null},
  "acl_mode": "workspace|restricted", "tags": ["legal"],
  "metadata": {"extracted": {"title": "...", "author": "...", "created": "..."}},
  "current_version": 1, "error_code": null, "error_message": null,
  "permissions": ["manage_acl", "read", "view", "write"],   // what the caller may do
  "created_at": "...", "updated_at": "..."
}
```

**Document access model** (`app/services/documents.py`):

| Action | Allowed when |
|---|---|
| view (metadata) | the caller can read it, or manages the workspace |
| read (content, download, search) | workspace read **and** (`acl_mode = workspace` **or** a grant) |
| write (edit, delete, reindex) | workspace write **and** (`acl_mode = workspace` **or** a write grant), **or** workspace manage |
| manage_acl | workspace manage, or a write grant |

The uploader always receives a write grant. Managing a workspace never implies reading
restricted content. Documents the caller cannot view return `404`.

### Search ✅ (Phase 4)
`POST /search` (rate limit `NEXA_SEARCH_RATE_LIMIT_PER_MINUTE`)
```jsonc
// request
{
  "query": "termination notice period",            // 1-1000 chars
  "workspace_ids": ["uuid"],                        // optional; can only narrow the caller's access
  "filters": {"collection_ids": [], "document_ids": [], "mime_types": [], "tags": []},
  "options": {"strategy": "hybrid", "rerank": true, "multi_query": 0, "compress": false, "top_k": 8}  // all optional
}
// response
{
  "trace_id": "uuid", "query": "...", "search_queries": ["..."],
  "results": [{
    "chunk_id": "uuid", "document_id": "uuid", "document_title": "...", "workspace_id": "uuid",
    "page_start": 4, "page_end": 4, "section_path": ["8. Termination"],
    "excerpt": "...either party may terminate with ninety (90) days written notice...",
    "score": 5.67, "scores": {"dense_rank": 2, "bm25_rank": 1, "fused": 0.0325, "rerank": 5.67},
    "flags": []                                     // prompt-injection screening flags of the chunk
  }],
  "sufficient": true, "reason": null,             // reasons: no_accessible_documents | no_results | low_relevance
  "timings_ms": {"search": 21, "hydrate": 7, "rerank": 140, "total": 190}
}
```
`GET /search/history?limit` → `[{trace_id, query, result_count, created_at}]` (the caller's searches).

### Conversations / QA ✅ (Phase 4)
| Method | Path | Notes |
|---|---|---|
| POST | `/conversations` | `{workspace_id, title?}`. The caller must be able to read the workspace (`404` otherwise) |
| GET | `/conversations` | the caller's conversations, most recent first |
| GET / DELETE | `/conversations/{id}` | owner only, and only while they can still read the workspace (`404` otherwise) |
| GET | `/conversations/{id}/messages` | messages with stored citations and `details` (evidence, explanation, conflicts, unsupported sentences, sources) |
| POST | `/conversations/{id}/messages` | `{content (≤ 4000), filters?, options?}`. With `Accept: text/event-stream` → SSE, otherwise JSON (`200` answer, `503` if the LLM is unavailable). Rate limit `NEXA_CHAT_RATE_LIMIT_PER_MINUTE`; `429 quota_exceeded` when the organisation's monthly token budget is used up |
| POST | `/messages/{id}/feedback` | `{value: 1 \| -1, comment?}` → `204` |

SSE events (each `data:` is JSON):

| event | data |
|---|---|
| `status` | `{"stage": "retrieving" \| "generating"}` |
| `sources` | `[{ordinal, chunk_id, document_id, document_title, page_start, page_end, section_path, excerpt, score, flags}]`, sent before generation (empty when evidence is insufficient) |
| `token` | `{"text": "..."}`: incremental `answer_markdown` (not yet validated) |
| `restart` | `{}`: discard streamed tokens (the provider switched to a fallback model mid-answer) |
| `answer` | final validated `AnswerOut`. **Authoritative**: replaces the streamed text |
| `error` | `{code: "llm_unavailable", message, message_id}` |
| `done` | `{"message_id": "uuid"}` |

```jsonc
// AnswerOut
{
  "message_id": "uuid",
  "status": "answered" | "insufficient" | "conflict" | "error",
  "answer_markdown": "The notice period is 90 days [S1].",          // sanitised: no HTML, links or images
  "evidence": [{"ordinal": 1, "quote": "...ninety (90) days written notice...",   // verbatim from the source
                "document_id": "uuid", "document_title": "...", "page_start": 4, "page_end": 4}],
  "explanation": "generated reasoning, kept separate from the evidence",
  "conflicts": [{"topic": "notice period", "sources": ["S1", "S3"], "note": "2022 version says 60 days"}],
  "citations": [ /* the cited sources, same shape as the `sources` event */ ],
  "unsupported_sentences": ["sentences without any citation"],
  "unsupported_citations_removed": 0,
  "reason": "no_results",                                            // only when status = insufficient before generation
  "usage": {"input_tokens": 5120, "output_tokens": 410, "cost_usd": 0.0287, "latency_ms": 4210}
}
```

When retrieval finds nothing sufficient, the answer is `insufficient` and **no generation
call is made**. A model refusal yields `status: "error"`; the call is still billed and
recorded.

### Document intelligence ✅ (Phases 4–5)
| Method | Path | Body → Response | Status |
|---|---|---|---|
| POST | `/documents/{id}/summarize` | `{style: "brief"\|"detailed"\|"bullets"}` → `{summary_markdown, citations:[{ordinal, chunk_id, chunk_index, page_start, page_end, section_path}], unsupported_citations_removed, truncated, llm_calls}` | ✅ |
| POST | `/documents/{id}/extract` | `{schema: <JSON Schema object>, instructions?}` → `{data, citations:[{field, ...chunk location}], invalid_citations_removed, truncated}`; `422` for unsupported schemas | ✅ |
| POST | `/documents/compare` | `{document_ids: [a, b], aspects?: string[≤10]}` → `{document_a, document_b, summary_markdown, differences:[{aspect, change: "changed"\|"only_in_a"\|"only_in_b", description, citations:[{document: "a"\|"b", ...chunk location}]}], unsupported_items_removed, truncated}`; differences without a valid citation are dropped | ✅ |
| POST | `/documents/{id}/questions` | `{count: 1–20}` → `{questions:[{question, answer, quote, source}], rejected, review_required: true}`; a question is kept only if its quote appears verbatim in the cited chunk | ✅ |

All four endpoints require read access to every document involved (`404` otherwise), share
the chat rate limit, and check the monthly budget.

### Analytics ⏳ (Phase 6)
`GET /analytics/usage?from&to&group_by=day|user|workspace` → queries, tokens, cost, p50/p95 latency.
`GET /analytics/documents` → counts by status/type, pages indexed, failures.

### Evaluation (internal, admin role) ⏳ (Phase 5)
`POST /eval/runs` `{dataset, split, config}` → `202 {run_id}`; `GET /eval/runs`, `GET /eval/runs/{id}`.

## 3. Status codes summary

| Code | When |
|---|---|
| 200/201/202/204 | success / created / accepted for async processing / no content |
| 401 | missing/expired token (`WWW-Authenticate: Bearer`) |
| 403 | authenticated, resource visible, action not permitted (e.g. viewer deleting) |
| 404 | not found **or not visible** to the caller |
| 409 | duplicate document, name conflicts |
| 413 / 415 | upload too large / unsupported or mismatched type |
| 422 | validation error (submitted values are never echoed back) |
| 429 | rate limit |
| 503 | dependency unavailable (readiness, LLM provider outage) |
