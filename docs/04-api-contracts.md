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

### Auth ⏳ (Phase 2)
| Method | Path | Body → Response |
|---|---|---|
| POST | `/auth/login` | `{email, password}` → `{access_token, token_type:"bearer", expires_in}` + `Set-Cookie: refresh` |
| POST | `/auth/refresh` | cookie → new access token, rotated refresh cookie (reuse ⇒ family revoked, 401) |
| POST | `/auth/logout` | revokes refresh family → `204` |
| GET | `/auth/me` | → `{id, email, full_name, org:{id,name}, org_role, workspaces:[{id,name,role}]}` |

### Organisation & users ⏳ (Phase 2, admin only)
`GET/POST /org/users`, `PATCH/DELETE /org/users/{user_id}` (role, active), `GET /org/audit-log`.

### Workspaces & collections ⏳ (Phase 2)
| Method | Path | Notes |
|---|---|---|
| GET/POST | `/workspaces` | list mine / create (org admin) |
| GET/PATCH/DELETE | `/workspaces/{ws}` | delete = archive |
| GET/POST/DELETE | `/workspaces/{ws}/members[/{user_id}]` | `{user_id, role: admin|editor|viewer}` |
| GET/POST | `/workspaces/{ws}/collections` | `{name, description}` |
| PATCH/DELETE | `/workspaces/{ws}/collections/{id}` | |

### Documents ⏳ (Phase 3)
| Method | Path | Request → Response |
|---|---|---|
| POST | `/workspaces/{ws}/documents` | `multipart/form-data`: `file`, optional `collection_id`, `title`, `tags[]`, `acl_mode` → `202 DocumentOut` · `409 {code:"conflict", details:{duplicate_of}}` · `413` · `415` |
| GET | `/workspaces/{ws}/documents` | filters `collection_id, status, tag, mime_type, q(title)`, cursor pagination → `Page[DocumentOut]` |
| GET | `/documents/{id}` | `DocumentOut` incl. `processing:{stage, progress, error_code}` |
| PATCH | `/documents/{id}` | `{title?, collection_id?, tags?, acl_mode?}` (acl change propagates to Qdrant payload before 200) |
| DELETE | `/documents/{id}` | `202` → status `deleting`; purge job removes vectors, chunks, blob |
| POST | `/documents/{id}/reindex` | `202` new version job |
| GET | `/documents/{id}/content?page=N` | page text + chunk boundaries for the citation viewer |
| GET | `/documents/{id}/download` | `302` to a 60-second presigned URL (after authz) |
| GET/PUT/DELETE | `/documents/{id}/permissions[/{user_id}]` | restricted-document ACL |
| GET | `/documents/{id}/events` | SSE: processing status updates |

```jsonc
// DocumentOut
{
  "id": "uuid", "workspace_id": "uuid", "collection_id": "uuid|null",
  "title": "Q3 Supplier Agreement", "original_filename": "supplier.pdf",
  "mime_type": "application/pdf", "size_bytes": 482113, "page_count": 14,
  "status": "queued|processing|indexed|failed|deleting",
  "processing": {"stage": "embed", "progress": 0.6, "error_code": null},
  "acl_mode": "workspace|restricted", "tags": ["legal"], "metadata": {"author": "..."},
  "current_version": 1, "created_at": "...", "updated_at": "..."
}
```

### Search ⏳ (Phase 4)
`POST /search`
```jsonc
// request
{
  "query": "termination notice period",
  "workspace_ids": ["uuid"],            // optional; intersected with the caller's access
  "filters": {"collection_ids": [], "document_ids": [], "mime_types": [], "tags": []},
  "top_k": 10,
  "strategy": "hybrid",                 // dense | bm25 | hybrid (admins/evaluators may pass a full config)
  "rerank": true
}
// response
{
  "results": [{
    "chunk_id": "uuid", "document_id": "uuid", "document_title": "...",
    "page_start": 4, "page_end": 4, "section_path": ["8. Termination"],
    "excerpt": "...either party may terminate with ninety (90) days written notice...",
    "highlights": [[12, 48]], "score": 0.87,
    "scores": {"dense_rank": 2, "bm25_rank": 1, "rerank": 0.87}
  }],
  "trace_id": "uuid", "timings_ms": {"embed": 9, "dense": 21, "bm25": 7, "rerank": 140, "total": 190}
}
```
`GET /search/history` → the caller's recent queries (from `retrieval_traces`).

### Conversations / QA ⏳ (Phase 4)
| Method | Path | Notes |
|---|---|---|
| GET/POST | `/conversations` | `{workspace_id, title?}` |
| GET/DELETE | `/conversations/{id}` | owner only |
| GET | `/conversations/{id}/messages` | messages with citations |
| POST | `/conversations/{id}/messages` | `Accept: text/event-stream` → SSE; otherwise `200 AnswerOut` |
| POST | `/messages/{id}/feedback` | `{value: 1|-1, comment?}` |

Request: `{"content": "What is the notice period?", "filters": {...}, "options": {"strategy": "hybrid"}}`

SSE event stream (each `data:` is JSON):

| event | data |
|---|---|
| `status` | `{"stage": "retrieving"|"reranking"|"generating"}` |
| `sources` | `[{"ordinal":1,"chunk_id","document_id","document_title","page_start","page_end","excerpt"}]` — sent before generation |
| `token` | `{"text": "..."}` |
| `answer` | final `AnswerOut` (below) after citation validation |
| `error` | error envelope body |
| `done` | `{"message_id": "uuid"}` |

```jsonc
// AnswerOut
{
  "message_id": "uuid",
  "status": "answered" | "insufficient" | "conflict",
  "answer_markdown": "The notice period is 90 days [S1]. ...",
  "evidence": [{"ordinal": 1, "quote": "...ninety (90) days written notice...", "document_id": "uuid",
                "document_title": "...", "page_start": 4, "page_end": 4}],
  "explanation": "Generated reasoning that connects the evidence (clearly labelled as such).",
  "conflicts": [{"topic": "notice period", "ordinals": [1, 3], "note": "2022 version says 60 days"}],
  "unsupported_citations_removed": 0,
  "usage": {"input_tokens": 5120, "output_tokens": 410, "cost_usd": 0.0287, "latency_ms": 4210}
}
```

### Document intelligence ⏳ (Phase 4–5)
| Method | Path | Body |
|---|---|---|
| POST | `/documents/{id}/summarize` | `{style: "brief"|"detailed"|"bullets", max_words?}` |
| POST | `/documents/compare` | `{document_ids: [a, b], aspects?: ["obligations", "dates"]}` → aligned differences with citations |
| POST | `/documents/{id}/questions` | `{count: 10, difficulty?}` → generated questions with source chunks |
| POST | `/documents/{id}/extract` | `{schema: <JSON Schema>, instructions?}` → JSON validated against the schema + per-field citations |

Long-running variants return `202 {job_id}` with `GET /jobs/{job_id}`.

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
