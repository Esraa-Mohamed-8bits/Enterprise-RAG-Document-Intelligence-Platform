# 03 — Database Schema

PostgreSQL is the source of truth. Qdrant holds only vectors and the minimal payload
needed for filtering; chunk **text** is read from PostgreSQL at hydration time, which
is also where authorisation is re-checked.

Conventions: UUID primary keys (`gen_random_uuid()`), `timestamptz` everywhere,
every tenant-owned table carries `org_id` (enables composite indexes and Postgres
row-level security), soft delete via `deleted_at` where users can delete.
This DDL is the design contract. Each phase implements its tables as SQLAlchemy models
(`backend/app/db/models.py`) plus an Alembic migration (`backend/migrations/versions/`);
a test asserts that models and migrations never drift apart.

| Migration | Tables | Phase |
|---|---|---|
| `0001` | organizations, users, refresh_tokens, workspaces, workspace_memberships, collections, audit_log | 2 ✅ |
| `0002` | documents, document_permissions, ingestion_jobs (+ `progress`), chunks | 3 ✅ |
| `0003` | conversations, messages (+ `payload`, `feedback_comment`), citations (+ `document_title`, `section_path`), retrieval_traces (+ `result_count`), usage_events (+ `cache_write_tokens`) | 4 ✅ |
| planned | eval_runs | 5 |

## 1. Entity relationship overview

```mermaid
erDiagram
    organizations ||--o{ users : has
    organizations ||--o{ workspaces : has
    workspaces ||--o{ workspace_memberships : has
    users ||--o{ workspace_memberships : has
    workspaces ||--o{ collections : has
    workspaces ||--o{ documents : contains
    collections |o--o{ documents : groups
    documents ||--o{ document_permissions : "restricted ACL"
    documents ||--o{ ingestion_jobs : processed_by
    documents ||--o{ chunks : split_into
    users ||--o{ conversations : owns
    conversations ||--o{ messages : contains
    messages ||--o{ citations : cites
    chunks ||--o{ citations : referenced_by
    users ||--o{ refresh_tokens : has
    organizations ||--o{ usage_events : accrues
    organizations ||--o{ audit_log : records
    organizations ||--o{ retrieval_traces : logs
```

## 2. DDL

```sql
CREATE EXTENSION IF NOT EXISTS citext;

-- ---------------------------------------------------------------- tenancy & identity
CREATE TABLE organizations (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name        text NOT NULL,
    slug        citext NOT NULL UNIQUE,
    settings    jsonb NOT NULL DEFAULT '{}',          -- e.g. monthly token budget
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TYPE org_role AS ENUM ('owner', 'admin', 'member');

CREATE TABLE users (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id         uuid NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    email          citext NOT NULL UNIQUE,
    full_name      text NOT NULL,
    password_hash  text,                               -- argon2id; NULL for SSO-only users
    org_role       org_role NOT NULL DEFAULT 'member',
    is_active      boolean NOT NULL DEFAULT true,
    failed_logins  integer NOT NULL DEFAULT 0,
    locked_until   timestamptz,
    last_login_at  timestamptz,
    password_changed_at timestamptz,                  -- drives the access-token "pwv" claim
    created_at     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_users_org ON users(org_id);

CREATE TABLE refresh_tokens (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id     uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    family_id   uuid NOT NULL,                         -- rotation chain; reuse => revoke family
    token_hash  bytea NOT NULL UNIQUE,                 -- SHA-256 of the opaque token, never the token
    expires_at  timestamptz NOT NULL,
    revoked_at  timestamptz,
    created_at  timestamptz NOT NULL DEFAULT now(),
    user_agent  text,
    ip          inet
);
CREATE INDEX ix_refresh_tokens_family ON refresh_tokens(family_id);

-- ---------------------------------------------------------------- workspaces
CREATE TABLE workspaces (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id       uuid NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    name         text NOT NULL,
    description  text,
    created_by   uuid REFERENCES users(id) ON DELETE SET NULL,
    created_at   timestamptz NOT NULL DEFAULT now(),
    archived_at  timestamptz,
    UNIQUE (org_id, name)
);

CREATE TYPE workspace_role AS ENUM ('admin', 'editor', 'viewer');

CREATE TABLE workspace_memberships (
    workspace_id  uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    user_id       uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    org_id        uuid NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    role          workspace_role NOT NULL,
    created_at    timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (workspace_id, user_id)
);
CREATE INDEX ix_memberships_user ON workspace_memberships(user_id);

CREATE TABLE collections (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id        uuid NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    workspace_id  uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    name          text NOT NULL,
    description   text,
    created_by    uuid REFERENCES users(id) ON DELETE SET NULL,
    created_at    timestamptz NOT NULL DEFAULT now(),
    UNIQUE (workspace_id, name)
);

-- ---------------------------------------------------------------- documents
CREATE TYPE document_status AS ENUM ('uploaded', 'queued', 'processing', 'indexed', 'failed', 'deleting');
CREATE TYPE acl_mode AS ENUM ('workspace', 'restricted');

CREATE TABLE documents (
    id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id             uuid NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    workspace_id       uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    collection_id      uuid REFERENCES collections(id) ON DELETE SET NULL,
    title              text NOT NULL,
    original_filename  text NOT NULL,                 -- display only; never used as a path
    mime_type          text NOT NULL,                 -- from magic-byte sniffing, not the client
    size_bytes         bigint NOT NULL CHECK (size_bytes > 0),
    sha256             bytea NOT NULL,
    storage_key        text NOT NULL,                 -- {org}/{doc}/{version}/original
    current_version    integer NOT NULL DEFAULT 0,    -- version visible to retrieval (0 = none yet)
    latest_version     integer NOT NULL DEFAULT 1,
    status             document_status NOT NULL DEFAULT 'uploaded',
    acl_mode           acl_mode NOT NULL DEFAULT 'workspace',
    page_count         integer,
    language           text,
    tags               text[] NOT NULL DEFAULT '{}',
    metadata           jsonb NOT NULL DEFAULT '{}',   -- extracted: author, created date, ...
    error_code         text,
    error_message      text,                          -- sanitised, user-safe
    uploaded_by        uuid REFERENCES users(id) ON DELETE SET NULL,
    created_at         timestamptz NOT NULL DEFAULT now(),
    updated_at         timestamptz NOT NULL DEFAULT now(),
    deleted_at         timestamptz
);
-- Duplicate detection: identical bytes cannot be live twice in one workspace.
CREATE UNIQUE INDEX ux_documents_ws_sha ON documents(workspace_id, sha256) WHERE deleted_at IS NULL;
CREATE INDEX ix_documents_ws_status ON documents(workspace_id, status) WHERE deleted_at IS NULL;
CREATE INDEX ix_documents_collection ON documents(collection_id);
CREATE INDEX ix_documents_tags ON documents USING gin(tags);

CREATE TABLE document_permissions (
    document_id  uuid NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    user_id      uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    org_id       uuid NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    permission   text NOT NULL CHECK (permission IN ('read', 'write')),
    granted_by   uuid REFERENCES users(id) ON DELETE SET NULL,
    created_at   timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (document_id, user_id)
);
CREATE INDEX ix_doc_perms_user ON document_permissions(user_id);

CREATE TYPE job_status AS ENUM ('queued', 'running', 'succeeded', 'failed', 'cancelled');

CREATE TABLE ingestion_jobs (
    id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id            uuid NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    document_id       uuid NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    document_version  integer NOT NULL,
    status            job_status NOT NULL DEFAULT 'queued',
    stage             text,                            -- extract | ocr | chunk | embed | index
    attempt           integer NOT NULL DEFAULT 0,
    pipeline_config   jsonb NOT NULL,                  -- parser, chunker, embedding model, sizes
    metrics           jsonb NOT NULL DEFAULT '{}',     -- pages, ocr_pages, chunks, durations per stage
    error_code        text,
    error_detail      text,                            -- internal; not shown to end users
    created_at        timestamptz NOT NULL DEFAULT now(),
    started_at        timestamptz,
    finished_at       timestamptz,
    UNIQUE (document_id, document_version)             -- idempotency: one job per version
);
CREATE INDEX ix_jobs_status ON ingestion_jobs(status, created_at);

CREATE TABLE chunks (
    id                uuid PRIMARY KEY,                -- uuid5(document_id, version, chunk_index) = Qdrant point id
    org_id            uuid NOT NULL,
    workspace_id      uuid NOT NULL,
    document_id       uuid NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    document_version  integer NOT NULL,
    chunk_index       integer NOT NULL,
    text              text NOT NULL,
    token_count       integer NOT NULL,
    page_start        integer,
    page_end          integer,
    section_path      text[] NOT NULL DEFAULT '{}',
    char_start        integer,
    char_end          integer,
    content_hash      bytea NOT NULL,
    ocr_confidence    real,                            -- NULL for digital text
    injection_flags   text[] NOT NULL DEFAULT '{}',    -- heuristic prompt-injection markers (informational)
    embedding_model   text NOT NULL,
    created_at        timestamptz NOT NULL DEFAULT now(),
    UNIQUE (document_id, document_version, chunk_index)
);
CREATE INDEX ix_chunks_doc_version ON chunks(document_id, document_version);

-- ---------------------------------------------------------------- conversations
CREATE TABLE conversations (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id        uuid NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    workspace_id  uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    user_id       uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title         text,
    summary       text,                                -- rolling memory for long conversations
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now(),
    deleted_at    timestamptz
);
CREATE INDEX ix_conversations_user ON conversations(user_id, updated_at DESC);

CREATE TABLE messages (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id              uuid NOT NULL,
    conversation_id     uuid NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role                text NOT NULL CHECK (role IN ('user', 'assistant')),
    content             text NOT NULL,
    answer_status       text CHECK (answer_status IN ('answered', 'insufficient', 'conflict', 'error')),
    retrieval_trace_id  uuid,
    model               text,
    input_tokens        integer,
    output_tokens       integer,
    latency_ms          integer,
    feedback            smallint CHECK (feedback IN (-1, 1)),
    created_at          timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_messages_conversation ON messages(conversation_id, created_at);

CREATE TABLE citations (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    message_id       uuid NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    ordinal          integer NOT NULL,                 -- the N in [SN]
    chunk_id         uuid REFERENCES chunks(id) ON DELETE SET NULL,
    document_id      uuid REFERENCES documents(id) ON DELETE SET NULL,
    document_version integer NOT NULL,
    page_start       integer,
    page_end         integer,
    quote            text NOT NULL,                    -- excerpt shown to the user
    rerank_score     real,
    UNIQUE (message_id, ordinal)
);

-- ---------------------------------------------------------------- observability
CREATE TABLE retrieval_traces (
    id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id             uuid NOT NULL,
    user_id            uuid NOT NULL,
    workspace_id       uuid,
    kind               text NOT NULL CHECK (kind IN ('search', 'chat', 'eval')),
    query              text NOT NULL,
    rewritten_queries  jsonb NOT NULL DEFAULT '[]',
    config             jsonb NOT NULL,                 -- full RetrievalConfig snapshot
    candidates         jsonb NOT NULL DEFAULT '[]',    -- [{chunk_id, dense_rank, bm25_rank, fused, rerank}]
    timings_ms         jsonb NOT NULL DEFAULT '{}',    -- per stage
    created_at         timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_traces_user ON retrieval_traces(user_id, created_at DESC);  -- search history

CREATE TABLE usage_events (
    id             bigserial PRIMARY KEY,
    org_id         uuid NOT NULL,
    workspace_id   uuid,
    user_id        uuid,
    kind           text NOT NULL,                      -- answer | condense | summarize | extract | embed_ingest | eval
    model          text,
    input_tokens   integer NOT NULL DEFAULT 0,
    output_tokens  integer NOT NULL DEFAULT 0,
    cache_read_tokens integer NOT NULL DEFAULT 0,
    cost_usd       numeric(12, 6) NOT NULL DEFAULT 0,  -- computed from a versioned price table
    latency_ms     integer,
    created_at     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_usage_org_time ON usage_events(org_id, created_at);

CREATE TABLE audit_log (
    id             bigserial PRIMARY KEY,
    org_id         uuid NOT NULL,
    actor_user_id  uuid,
    action         text NOT NULL,                      -- e.g. document.delete, permission.grant, auth.login_failed
    resource_type  text,
    resource_id    uuid,
    ip             inet,
    request_id     text,
    metadata       jsonb NOT NULL DEFAULT '{}',
    created_at     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_audit_org_time ON audit_log(org_id, created_at DESC);

-- ---------------------------------------------------------------- evaluation
CREATE TABLE eval_runs (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    dataset_name   text NOT NULL,
    dataset_hash   text NOT NULL,                      -- sha256 of the dataset file(s)
    split          text NOT NULL CHECK (split IN ('dev', 'test')),
    git_sha        text NOT NULL,
    config         jsonb NOT NULL,
    metrics        jsonb NOT NULL,                     -- aggregated, with CIs
    per_question   jsonb NOT NULL,                     -- raw per-item results for audit
    started_at     timestamptz NOT NULL,
    finished_at    timestamptz NOT NULL
);
```

## 3. Authorisation predicate (used in hydration and listing)

```sql
-- :user_id, :org_id are bound from the authenticated principal, never from input.
SELECT c.*
FROM chunks c
JOIN documents d ON d.id = c.document_id
              AND d.current_version = c.document_version
              AND d.status = 'indexed'
              AND d.deleted_at IS NULL
JOIN workspace_memberships m ON m.workspace_id = d.workspace_id AND m.user_id = :user_id
WHERE c.id = ANY(:candidate_ids)
  AND d.org_id = :org_id
  AND (d.acl_mode = 'workspace'
       OR EXISTS (SELECT 1 FROM document_permissions p
                  WHERE p.document_id = d.id AND p.user_id = :user_id));
```

Any candidate returned by Qdrant but dropped by this query is logged as a
**security event** (it indicates index/ACL drift) and triggers reconciliation.

## 4. Qdrant collection layout

Collection `chunks__{embedding_model_slug}` (one per embedding model → blue/green re-index):

| Field | Type | Index |
|---|---|---|
| point id | UUID = `chunks.id` | — |
| vector `dense` | float[dim], cosine | HNSW |
| vector `bm25` | sparse, `modifier: idf` | inverted |
| `org_id` | keyword | payload index, `is_tenant: true` |
| `workspace_id` | keyword | payload index |
| `document_id` | keyword | payload index |
| `collection_id` | keyword | payload index |
| `restricted` | bool | payload index |
| `document_version` | integer | payload index |
| `mime_type`, `tags` | keyword | payload index |

No chunk text is stored in Qdrant: a compromised or misconfigured vector tier exposes
vectors and ids, not document content.

## 5. Row-level security (Phase 7 hardening)

All tenant tables get `ALTER TABLE ... ENABLE ROW LEVEL SECURITY` with a policy
`org_id = current_setting('app.org_id')::uuid`; the API sets `SET LOCAL app.org_id`
per transaction from the authenticated principal. The application role is not the
table owner, so policies apply to it.
