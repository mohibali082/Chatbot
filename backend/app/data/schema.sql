-- Creative Copilot schema. Idempotent: safe to run on every start.
-- LangGraph's checkpoint tables are created separately by AsyncPostgresSaver.setup().

CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS users (
    id            TEXT PRIMARY KEY,
    display_name  TEXT NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Ad performance (seeded by scripts/seed_ads.py). Metrics are lifetime totals per ad.
CREATE TABLE IF NOT EXISTS ads (
    user_id      TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    ad_id        TEXT NOT NULL,
    ad_name      TEXT NOT NULL,
    campaign     TEXT NOT NULL,
    format       TEXT NOT NULL CHECK (format IN ('video', 'image')),
    duration_s   INTEGER,
    hook         TEXT NOT NULL,
    cta          TEXT NOT NULL,
    launched_on  DATE NOT NULL,
    spend        NUMERIC(14, 2) NOT NULL CHECK (spend >= 0),
    impressions  INTEGER NOT NULL CHECK (impressions >= 0),
    clicks       INTEGER NOT NULL CHECK (clicks >= 0 AND clicks <= impressions),
    purchases    INTEGER NOT NULL CHECK (purchases >= 0 AND purchases <= clicks),
    revenue      NUMERIC(14, 2) NOT NULL CHECK (revenue >= 0),
    PRIMARY KEY (user_id, ad_id),
    CONSTRAINT ads_duration_matches_format CHECK (
        (format = 'video' AND duration_s > 0) OR (format = 'image' AND duration_s IS NULL)
    )
);
CREATE INDEX IF NOT EXISTS ix_ads_user_launched ON ads (user_id, launched_on);

CREATE TABLE IF NOT EXISTS conversations (
    id          UUID PRIMARY KEY,
    user_id     TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title       TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_conversations_user ON conversations (user_id, updated_at DESC);

-- One row per completed (or failed) chat turn: what the UI shows, plus cost and trace link.
-- The agent's own memory (messages, tool calls) lives in the LangGraph checkpoint tables.
CREATE TABLE IF NOT EXISTS turns (
    id              BIGSERIAL PRIMARY KEY,
    conversation_id UUID NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    user_id         TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    question        TEXT NOT NULL,
    answer          TEXT,
    error           TEXT,
    citations       JSONB NOT NULL DEFAULT '[]'::jsonb,
    tools_used      JSONB NOT NULL DEFAULT '[]'::jsonb,
    grounding       JSONB,
    trace_id        TEXT,
    input_tokens    INTEGER NOT NULL DEFAULT 0,
    output_tokens   INTEGER NOT NULL DEFAULT 0,
    cost_usd        NUMERIC(12, 6) NOT NULL DEFAULT 0,
    latency_ms      INTEGER,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_turns_conversation ON turns (conversation_id, id);

CREATE TABLE IF NOT EXISTS documents (
    id               UUID PRIMARY KEY,
    user_id          TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    conversation_id  UUID REFERENCES conversations(id) ON DELETE SET NULL,
    filename         TEXT NOT NULL,
    mime_type        TEXT NOT NULL,
    kind             TEXT NOT NULL CHECK (kind IN ('pdf', 'text', 'video')),
    storage_path     TEXT NOT NULL,
    size_bytes       BIGINT NOT NULL,
    status           TEXT NOT NULL DEFAULT 'queued'
                     CHECK (status IN ('queued', 'processing', 'ready', 'failed')),
    stage            TEXT,
    progress         INTEGER NOT NULL DEFAULT 0 CHECK (progress BETWEEN 0 AND 100),
    error            TEXT,
    doc_type         TEXT,
    summary          TEXT,
    page_count       INTEGER,
    duration_s       NUMERIC(10, 2),
    analysis         JSONB,
    trace_id         TEXT,
    cost_usd         NUMERIC(12, 6) NOT NULL DEFAULT 0,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_documents_user ON documents (user_id, created_at DESC);
-- File bytes when STORAGE_BACKEND=db (hosts without a shared disk); NULL when the file is on disk.
ALTER TABLE documents ADD COLUMN IF NOT EXISTS content BYTEA;

-- Retrieval units. Exactly one location style is used per chunk:
-- pages (PDF), lines (text) or seconds (video).
CREATE TABLE IF NOT EXISTS chunks (
    id           BIGSERIAL PRIMARY KEY,
    document_id  UUID NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    user_id      TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    ord          INTEGER NOT NULL,
    section      TEXT,
    text         TEXT NOT NULL,
    page_start   INTEGER,
    page_end     INTEGER,
    line_start   INTEGER,
    line_end     INTEGER,
    start_s      NUMERIC(10, 2),
    end_s        NUMERIC(10, 2),
    embedding    vector(768) NOT NULL,
    tsv          tsvector GENERATED ALWAYS AS (
                     to_tsvector('english', coalesce(section, '') || ' ' || text)
                 ) STORED
);
CREATE INDEX IF NOT EXISTS ix_chunks_user_doc ON chunks (user_id, document_id);
CREATE INDEX IF NOT EXISTS ix_chunks_tsv ON chunks USING gin (tsv);
CREATE INDEX IF NOT EXISTS ix_chunks_embedding ON chunks USING hnsw (embedding vector_cosine_ops);

-- Rules extracted from guideline documents at ingestion time (rule catalog).
CREATE TABLE IF NOT EXISTS doc_rules (
    id           BIGSERIAL PRIMARY KEY,
    document_id  UUID NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    user_id      TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    ord          INTEGER NOT NULL,
    rule_ref     TEXT,
    rule         TEXT NOT NULL,
    category     TEXT NOT NULL,
    section      TEXT,
    page         INTEGER,
    line_start   INTEGER
);
CREATE INDEX IF NOT EXISTS ix_doc_rules_doc ON doc_rules (user_id, document_id, ord);

-- Postgres-backed job queue for background ingestion (claimed with FOR UPDATE SKIP LOCKED).
CREATE TABLE IF NOT EXISTS jobs (
    id           BIGSERIAL PRIMARY KEY,
    document_id  UUID NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    kind         TEXT NOT NULL DEFAULT 'ingest',
    status       TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'running', 'done', 'failed')),
    attempts     INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    run_after    TIMESTAMPTZ NOT NULL DEFAULT now(),
    locked_at    TIMESTAMPTZ,
    last_error   TEXT,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_jobs_claim ON jobs (status, run_after);

-- Every model call (chat, ingestion, embeddings, video, eval judge) with tokens and cost.
CREATE TABLE IF NOT EXISTS llm_usage (
    id               BIGSERIAL PRIMARY KEY,
    user_id          TEXT,
    conversation_id  UUID,
    document_id      UUID,
    trace_id         TEXT,
    purpose          TEXT NOT NULL,
    model            TEXT NOT NULL,
    input_tokens     INTEGER NOT NULL DEFAULT 0,
    output_tokens    INTEGER NOT NULL DEFAULT 0,
    cost_usd         NUMERIC(12, 6) NOT NULL DEFAULT 0,
    latency_ms       INTEGER,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_llm_usage_conversation ON llm_usage (conversation_id);
