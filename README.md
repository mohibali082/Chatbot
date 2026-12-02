# Creative Copilot

A chat agent for marketing teams, built on **LangGraph**. It answers questions about two sources in the same conversation:

1. **Stored ad performance data**: a Postgres table of 40 synthetic ads (seeded by a committed script).
2. **Material the user uploads**: PDFs, text/Markdown files and (optionally) videos, processed in the background.

Numbers are computed in SQL, never by the model. Every claim about an upload carries a citation (`[lumen_brand_guide.pdf, p.1, §3 Hooks]`, `[brief.md, lines 28-31, §Budget and KPIs]`, `[ad.mp4, 00:03-00:07]`). Every chat turn and every upload is traced in Arize Phoenix with inputs, outputs, tokens, latency and cost, grouped by conversation.

---

## 1. Run it

Requirements: Docker (with Compose v2) and a free Gemini API key from https://aistudio.google.com/apikey.

```bash
git clone https://github.com/mohibali082/Chatbot.git
cd Chatbot
cp .env.example .env          # then set GEMINI_API_KEY=...
docker compose up --build     # or: make up
```

| What | URL |
|---|---|
| Web UI | http://localhost:3000 |
| API (OpenAPI docs) | http://localhost:8000/docs |
| Traces (Arize Phoenix) | http://localhost:6006 |

If a port is taken on your machine, set `WEB_PORT`, `API_PORT` or `PHOENIX_PORT` in `.env`.

**Try it:** in the UI, upload `sample_docs/lumen_brand_guide.pdf` and `sample_docs/winter_glow_campaign_brief.md`, wait for the status to show *ready*, then ask:

1. What are the main rules in the brand guide I uploaded?
2. Which five ads had the best ROAS last month?
3. Of those five, which had the lowest cost per purchase?
4. Do the hooks of our five ads with the highest CTR follow the brand guide? Point to the rules they break.
5. What does the brand guide say about discounts? *(It says nothing, and the agent says so.)*

Each answer shows the tools used, its sources, latency and cost; the header shows the cost of the whole conversation. Tick **Developer details** (top bar) to also see the model, tokens and **View trace ↗** links.

| Task | Command |
|---|---|
| Tests (unit + integration, separate `copilot_test` DB, no API key needed) | `make test` or `docker compose run --rm migrate pytest -q` |
| Evaluation set (10 questions with expected answers; needs the key, stack running) | `make eval` or `docker compose exec api python -m eval.run_eval` |
| MCP server exposing the agent's tools (port 8765) | `make mcp` or `docker compose --profile mcp up mcp` |
| Re-seed ads (dates move with "today") | `make seed` |
| Delete all data | `make reset` (`docker compose down -v`) |
| Deploy to Vercel (UI + API as a function, Neon Postgres, Phoenix Cloud) | see [docs/DEPLOY_VERCEL.md](docs/DEPLOY_VERCEL.md) |
| Deploy to Railway (same containers as Compose) | see [docs/DEPLOY_RAILWAY.md](docs/DEPLOY_RAILWAY.md) |

---

## 2. How I approached it

I split the problem into four parts with hard boundaries, plus one concern that runs through all of them:

| Part | Responsibility | Code |
|---|---|---|
| **Ingestion** | turn an upload into cited, searchable units and a rule catalog, in the background | `app/ingestion/`, `worker/` |
| **Retrieval** | find the right passages, or none, with scores I can inspect | `app/retrieval/` |
| **Agent** | decide which source(s) a question needs, call tools, answer with citations | `app/agent/` |
| **API / UI** | upload, status, conversations, streaming | `app/api/`, `frontend/` |
| *Observability* | trace every step, cost of every call, eval set | `app/observability/`, `eval/` |

Then I read the five sample questions as **test cases that reveal traps**, and designed against each one:

| Question | The trap | What I did |
|---|---|---|
| "Best ROAS **last month**" | "Last month" is relative, and the model is bad at dates. The schema has only `launched_on` and lifetime totals. | The tool takes `period="last_month"` and resolves it **in code** to the previous calendar month. The resolved range is in the tool output and the trace. Seed dates are relative to today, so last month always has data. |
| "Numbers must be **calculated**, not estimated" | LLMs re-round, average ratios, and make up figures. | Typed tools compute every metric in SQL. Aggregates are ratios of sums, not averages of ratios. A `finalize` node checks every number in the answer against the tool outputs and flags any it cannot find, in the UI and in the trace. |
| "Of **those five**…" | The follow-up needs the earlier *result set*, not just the chat text, and must survive a restart. | The graph state keeps `last_ad_ids`, checkpointed in Postgres. A test rebuilds the graph and checkpointer from scratch and the follow-up still works. |
| "Do the **hooks** follow the brand guide?" | Two sources plus a judgment; it needs precise rules to cite. | At ingestion, one structured LLM call extracts a **rule catalog** (rule ID, text, section, page). The agent gets the hooks via SQL, the rules via `get_document_rules`, then judges. The seed hooks and the brand guide were **written together**, so some top-CTR hooks really do break specific rules. |
| "What does it say about **discounts**?" | Vector search always returns *something*, which invites a made-up answer. | Hybrid search drops vector-only hits below a similarity threshold, so off-topic queries return **no passages**. The tool then says "the material does not cover this", and the prompt forbids filling the gap. The sample brief *does* mention an offer, which tests that the agent does not attribute it to the brand guide. |
| "**Main rules**" | A summary question; top-k chunks give a partial answer. | Answered from the rule catalog, not top-k retrieval. |

**What I left out, and why:**
- **Free-form text-to-SQL.** Typed tools are deterministic, safe, and easy to test against a reference implementation; the questions in scope don't need arbitrary SQL. (Next week: a guarded read-only SQL tool for long-tail questions.)
- **Real authentication.** I implemented data *isolation* (every query is scoped to a user taken from server-side config, never from the LLM), but identity is a demo `X-User-Id` header.
- **Rerankers, OCR, a deployed URL.** See §9.

---

## 3. Architecture

```mermaid
flowchart LR
  subgraph Browser
    UI["React + TS UI<br/>upload · status · chat (SSE) · cost · trace links"]
  end
  subgraph Docker Compose
    WEB["nginx (web)<br/>serves UI, proxies /api"]
    API["FastAPI (api)<br/>uploads · conversations · SSE"]
    G["LangGraph agent<br/>guard_input → prepare → agent ⇄ tools → finalize"]
    W["Worker<br/>parse → chunk → extract rules → embed"]
    DB[("Postgres 16 + pgvector<br/>ads · documents · chunks · doc_rules<br/>jobs · turns · llm_usage · LangGraph checkpoints")]
    PX["Arize Phoenix<br/>traces · sessions · tokens · cost"]
    MCP["MCP server (optional)"]
  end
  GEM["Google Gemini API<br/>chat · embeddings · video"]

  UI --> WEB --> API
  API --> G
  G -- "typed tools (SQL, hybrid search)" --> DB
  API -- "insert document + job" --> DB
  W -- "claim job: FOR UPDATE SKIP LOCKED" --> DB
  G --> GEM
  W --> GEM
  API -. OTLP .-> PX
  W -. OTLP .-> PX
  MCP --> DB
```

### Chat turn
1. `POST /api/conversations/{id}/messages` starts the turn in its own task, so the turn is saved even if the browser disconnects. It streams SSE events: `trace`, `tool_call`, `tool_result`, `token`, `done`/`error`.
2. A root span `chat_turn` (session id = conversation id) wraps the LangGraph run:

```
START → guard_input ──(blocked)──► finalize → END
              │
              └──► prepare → agent ──(tool calls?)──► tools → track_results ─┐
                               ▲                                              │
                               └──────────────────────────────────────────────┘
                             agent ──(final answer)──► finalize → END
```

| Node | What it does |
|---|---|
| `guard_input` | Input guardrail (see [Guardrails](#guardrails)): blocks prompt injection, model-disclosure probes, off-topic and harmful requests with a fixed reply, without calling the main model. |
| `prepare` | Loads per-turn context: today's date and the resolved "last month", a data overview (ad count, campaigns), and the user's uploads with their status. A document still processing is named as such. |
| `agent` | Gemini with 6 tools bound. It chooses ad data, documents, or both. After `AGENT_MAX_TOOL_ROUNDS` it must answer with what it has. History is trimmed to recent turns and cleaned of dangling tool calls. |
| `tools` | `ToolNode`. Tool errors go back to the model as text, so it can correct an argument. |
| `track_results` | Stores the ad IDs of the latest ad result set in `last_ad_ids` (used for "those five"). |
| `finalize` | Output guardrail first (no model, prompt or key leaks), then the number-grounding check: numbers in the answer that are not in any tool output are listed in `grounding.unsupported`. |

3. The final state is read from the checkpointer. Citations come from the tool *artifacts*, marked `cited` when the label appears in the answer. The turn row (answer, citations, tools, tokens, cost, latency, trace id) goes into `turns`, and every model call goes into `llm_usage`.

**Tools** (`app/agent/tools/`). The user and "today" come from the graph config, never from model arguments.

| Tool | Purpose |
|---|---|
| `query_ads` | Filter (period/dates, campaign, format, ad IDs) and rank ads by any metric. ROAS, CTR %, CVR %, cost per purchase, CPC and CPM are computed in SQL, `NULLIF`-safe, with ties broken by ad ID. |
| `aggregate_ads` | Group by campaign, format, CTA or launch month. Gives ratios of sums plus explicitly labelled `mean_ad_*` averages. |
| `get_ads` | Full rows (hook, CTA, duration) for given IDs. |
| `search_documents` | Hybrid search with citation labels; an empty result explicitly means "not covered". |
| `get_document_rules` | The rule catalog extracted at ingestion, with citations. |
| `get_video_analysis` | Video summary, opening hook, segments and key moments with timestamps. |

### Upload
`POST /api/uploads` checks the type by extension **and** first bytes (magic numbers) and enforces size limits. It saves the file to a shared volume, then inserts a `documents` row and a `jobs` row in one transaction and returns `202` with a document id. `GET /api/uploads/{id}` reports `status` (queued → processing → ready | failed), `progress`, `stage`, `error` and a trace link. The UI polls it.

The **worker** claims jobs with `SELECT … FOR UPDATE SKIP LOCKED`, which is safe with several workers. It retries transient errors with backoff and fails unsupported or corrupt files at once. It reclaims jobs whose worker crashed, so uploads survive restarts.

| Kind | Pipeline (one `ingest_document` trace, one span per step) |
|---|---|
| PDF | PyMuPDF → headings detected from font size/weight → section paths, page numbers kept, running headers/footers removed, ligatures normalised → section-aware chunks (≤1,800 chars, never across sections) → **rule catalog + summary + document type** (one structured Gemini call) → embeddings (`gemini-embedding-001`, 768-d) → stored in one transaction |
| Text / Markdown | Same, with heading paths and **line numbers** instead of pages |
| Video (bonus) | Gemini File API → one structured call that watches the video: summary, opening hook (spoken and on-screen), 3-10 s segments with transcript and visuals, key moments → stored as JSON and as timestamped chunks |

---

## 4. Stack, and why

| Choice | Why it fits | Trade-off accepted |
|---|---|---|
| **Gemini** (`gemini-3.8-flash` for chat, ingestion and video; `gemini-3.5-flash-lite` as the eval judge; `gemini-embedding-001`) | Free tier, solid tool calling, and it **reads video natively** with timestamps. Chat, embeddings and video come from one provider and one key. A different (cheaper) model judges the eval, so the answer model doesn't grade itself. Model ids are config. | Free-tier rate limits (retries with backoff; the eval waits between questions). Model ids get retired, so they are pinned in `.env` and checked with ListModels. |
| **Postgres + pgvector for everything** (ads, chunks/vectors, full-text, job queue, checkpoints, usage) | One store to run, back up and reason about. Transactions span "document + job" and "chunks + rules + status". Hybrid search is a single SQL query. | Not tuned for millions of vectors (HNSW index is fine far beyond this scale). |
| **Postgres job queue + worker process** | Survives restarts (unlike FastAPI `BackgroundTasks`) with no Redis or Celery. Retries, backoff and stale-lock recovery take about 40 lines of SQL. | Polling (1 s), and no queue dashboard beyond the `jobs` table. |
| **Hybrid retrieval** (cosine + `tsvector`, Reciprocal Rank Fusion) with a similarity threshold | Keywords catch exact terms ("WARM15", "SPF"); vectors catch paraphrases; the threshold enables abstention. | The threshold (`RETRIEVAL_MIN_SIMILARITY=0.58`) was **calibrated by measurement**: with `gemini-embedding-001` at 768 dimensions, unrelated text scores ~0.52-0.53 and relevant passages ~0.60-0.70. It must be re-measured if the embedding model changes. Keyword hits always pass it. |
| **Rule catalog at ingestion** | Rules questions ("main rules", hook compliance) need the whole guide, precisely cited; top-k chunks give partial answers. | One extra LLM call per upload (about $0.005). |
| **Typed tools instead of text-to-SQL** | Deterministic and injection-proof, and tested against a reference implementation. | Less flexible for unusual questions. |
| **LangGraph `StateGraph` (custom, not `create_react_agent`)** | Every node is visible in traces and testable. State holds what a follow-up needs (`last_ad_ids`). `AsyncPostgresSaver` gives persistence. | A bit more code than the prebuilt agent. |
| **Arize Phoenix** (self-hosted, one container) + OpenInference instrumentation | Reviewers get the trace UI from `docker compose up`, no account. LangGraph nodes, LLM calls and tools are traced automatically. Sessions group traces by conversation. | Phoenix may not know every model's price, so **I also compute cost myself** from token usage (including cached tokens) and a price table, and put it on every root span (`copilot.cost_usd`, plus a per-call breakdown in `metadata`), on each turn and in the UI. Verified identical to Phoenix's own figure. |
| **FastAPI + SSE**, **React + TypeScript (Vite)**, **nginx** | Matches the team's stack. SSE streams tokens and tool progress; nginx serves the UI and proxies `/api` (no CORS, keys stay server-side). | |

---

## 5. Observability: debugging a bad answer

Tick **Developer details** in the top bar to show the model name, token counts and the trace links (hidden by default so the demo UI stays clean; per-turn latency and cost, and the conversation cost, are always shown). In Phoenix (http://localhost:6006 → project **creative-copilot**):

1. **Find it.** Open the trace from the UI link, or use *Sessions* (one per conversation) to see every turn of a conversation, plus uploads made inside it.
2. **See why.** The `chat_turn` span shows the question, the final answer, the prompt version, the model, and the cost in `metadata.cost` (per-call model, tokens, latency, USD). Under it:
   - `prepare`: exactly what context the model was given (date, "last month" range, document list and statuses).
   - `agent` → `ChatGoogleGenerativeAI`: the full prompt (system prompt, history), the tool calls the model chose, and tokens.
   - `query_ads` / `aggregate_ads`: the arguments and the **resolved filters** (date range), plus the rows returned.
   - `search_documents` → `hybrid_search` (RETRIEVER span): every passage with its RRF score, cosine similarity, keyword-match flag and citation, plus `retrieval.dropped_below_threshold`. This is how you tell "retrieval missed it" from "the model ignored it".
   - `guard_input`: the input guardrail's verdict (and a `guardrail_classifier` LLM span when the classifier ran).
   - `finalize`: `grounding.unsupported` lists numbers in the answer that no tool returned.
   - Blocked turns carry `copilot.guardrail.triggered=true` plus `category`, `source` and `reason` on the `chat_turn` span, so you can filter every blocked attempt.
3. **See cost and time.** Latency for each span, token counts on each LLM span, and the total USD on the root span. The same numbers are in the `turns` and `llm_usage` tables.

Uploads produce an `ingest_document` trace (parse → chunk → `extract_rules` LLM call → `embed`), linked from the document in the UI.

### Guardrails

Three layers keep the assistant on task (`backend/app/agent/guardrails.py`, system prompt `v1.5`):

| Layer | Where | What it does |
|---|---|---|
| Prompt rules | `prompts.py`, "Rules that never change" | Identity (never names the model or provider), no revealing or overriding the instructions, marketing-only scope, no secrets, document text is data |
| Input guard | graph node `guard_input`, before the agent | A pattern check (free) catches prompt injection and "what model are you" probes. Then a small LLM classifier (`JUDGE_MODEL`, ~$0.00016 and ~1 s per message) catches reworded, other-language, off-topic and harmful requests. A blocked message gets a fixed reply and the main model is never called. The classifier fails open: if it errors, the prompt rules and output guard still apply |
| Output guard | `finalize` | Replaces an answer that names a model or provider, quotes the system prompt or contains a key-like string (unless the user's own documents contain that word) |

The number check no longer runs on guardrail replies, so these never show the "not found in tool results" warning. Turn the classifier off with `GUARDRAIL_LLM_CHECK=false`; the pattern check and output guard always run.

## 6. Evaluation

`backend/eval/questions.yaml` holds **10 questions, each with a written `expected_answer`**:
- **all 7 questions from the brief**: Q1-Q5, plus Q6-Q7 about video, which run only when a processed video exists;
- **3 similar ones**: campaign totals (ratio of sums), unapproved CTAs (data checked against the guide), and the brief's target ROAS vs last month's actual (two documents plus data).

Without a video, 8 questions run.

- **Expected answers are computed, not hard-coded.** `eval/ground_truth.py` recomputes them from the raw rows with plain Python (`app/data/metrics.py`), independent of the agent's SQL. This matters because seed dates move with "today".
- **Checks:** ad IDs present, numbers present (within rounding), citation to the right file, and an **LLM judge** with a rubric for the qualitative ones (rule summary, hook violations against the reference list in `seed_ads.HOOK_RULE_VIOLATIONS`, abstaining on discounts).
- **Output:** a pass/fail table with latency, cost and a trace link per question, plus `eval/results/latest.json`, which holds each question's written expected answer, the concrete expected values for today's data, the actual answer and every check. `--min-pass-rate` sets the exit code; CI uses 0.8.
- **CI** (`.github/workflows/ci.yml`): backend tests against a pgvector service, a type-checked frontend build, and the eval run on push when the `GEMINI_API_KEY` secret is set.

**Latest live result: 10/10 passed** (8 core questions plus 2 video questions; `gemini-3.8-flash`, judge `gemini-3.5-flash-lite`).

The **tests** (`backend/tests`, 86 tests, no API key needed: they use a scripted fake LLM and a hashing embedder) cover:
- guardrails: 15 attack phrases blocked, 12 marketing questions that look similar but must pass, output leaks, classifier fail-open, and blocked turns that never call the model;
- SQL metrics vs the Python reference, the "last month" boundaries (including leap years), and seed invariants;
- user isolation, the job queue (lock, retry, crash recovery, heartbeat), and ingestion → hybrid search (including returning nothing for an off-topic query);
- the agent follow-up after a simulated restart, recovery from a failed turn, number grounding, cost (including cached tokens), and API validation and isolation;
- serverless mode: uploads stored in Postgres and processed by `POST /api/jobs/run` (only the caller's jobs), size limits, and the health flags the UI uses.

A full manual and automated QA pass on the live system (API battery, security, resilience, observability, UI in a real browser) is written up in [`docs/QA_REPORT.md`](docs/QA_REPORT.md).

## 7. Assumptions

- **"Last month"** = ads *launched* in the previous calendar month. The schema has lifetime totals, not daily metrics, so "performance last month" cannot be split by day. The agent states the date range it used.
- **Metrics:** ROAS = revenue / spend and CTR = clicks / impressions (from the brief); also CVR = purchases / clicks and cost per purchase = spend / purchases (undefined when purchases = 0, sorted last). Group metrics are ratios of sums. Currency is PKR throughout.
- **Today** is the server date, or `APP_TODAY`. Seed dates are generated **relative to today** on every start (deterministic values, shifting dates), so the demo never goes stale.
- **"The brand guide I uploaded"** = the user's document classified as `brand_guide` (newest first). The agent sees the list of uploads with ids and types.
- **Users:** two seeded demo tenants (`demo` = Lumen Skincare, `northwind` = Northwind Coffee), chosen in the UI or with the `X-User-Id` header. Ad IDs overlap between tenants on purpose, to show isolation.
- **Video:** 30 s to 3 min ads. Timestamps come from Gemini's own reading of the video.
- **"Grouped by conversation"** applies to uploads too: an upload belongs to the conversation it was made in. In the UI, uploading with no conversation open starts one, so the upload's processing trace and the chat that follows share one Phoenix session. Uploads made directly through the API without a `conversation_id` get their own session (`upload-<document id>`). Documents themselves belong to the *user*, so any of their conversations can use them.
- All sample material (brand, guide, brief, ads) is fictional and written for this project.

## 8. Known limitations

- **No OCR:** scanned PDFs fail with a clear message. Heading detection is heuristic (font size and weight, line by line); running headers/footers are only removed from the page margins.
- **Rule-dense documents cost more to ingest:** rule extraction writes every rule out (in parallel batches for long documents). A 30-page PDF with 720 numbered rules took ~2.5 min and ~$0.18. If a batch fails, the document is still searchable and its status says the rules are partial.
- The rule catalog depends on one LLM extraction; a missed rule is still reachable through `search_documents`.
- Guardrails reduce, not eliminate, prompt-injection risk: patterns are narrow on purpose (to avoid blocking real questions) and the classifier is an LLM. Streamed text appears before the output guard runs; a leaking answer is replaced when the turn completes.
- The number check is a heuristic warning, not a hard guarantee (it ignores small integers, IDs, dates and citations).
- One turn at a time per conversation is enforced **in-process** (a single API replica). Several replicas would need a Postgres advisory lock.
- Free-tier Gemini quotas are small; a full eval run can hit them (the CLI waits between questions; switch `CHAT_MODEL` to a lite model such as `gemini-3.5-flash-lite` if needed). Gemini model ids are retired over time: check with ListModels and update `.env`.
- Video timestamps come from Gemini; on a generated test video they were within about 1 s of the true scene boundaries.
- Phoenix runs **without authentication** for the local demo. Enable `PHOENIX_ENABLE_AUTH` for any shared deployment.
- Identity is a header, not real auth.
- **On Vercel** (serverless mode, see [docs/DEPLOY_VERCEL.md](docs/DEPLOY_VERCEL.md)): uploads are limited to 4 MB (the platform's request limit), are processed only while the app is open (the UI calls `/api/jobs/run`; there is no always-on worker), trace links need a Phoenix Cloud login, and seed dates are fixed at the bootstrap run (pin `APP_TODAY`).

## 9. With another week

1. **Real auth** (OIDC) and **Postgres row-level security** as a second isolation layer below the app's `user_id` scoping.
2. **Daily metrics table** (`ad_daily_stats`) so "last month" can mean "performance during last month".
3. A **guarded read-only SQL tool** (parse with sqlglot, allow-list tables, enforce `user_id`) for long-tail analytics.
4. Retrieval quality: **contextual chunk headers**, a reranker for long documents, OCR (Tesseract or Gemini) for scanned PDFs, and per-document thresholds tuned on a labelled set.
5. **Eval as a regression gate:** more questions (adversarial, multi-document, ambiguous dates), with judge calibration against human labels and Phoenix datasets/experiments to compare prompt versions.
6. **Deployment:** Cloud Run (api and worker) + Neon/Supabase Postgres with pgvector + Vercel for the UI, with Phoenix Cloud or a protected Phoenix instance.
7. Cancel and regenerate in the UI, and conversation titles from an LLM.

## 10. Cost (measured, at paid-tier list prices; $0 on the free tier)

Prices used (configurable via `MODEL_PRICES_JSON`): `gemini-3.8-flash` $0.75 per 1M input tokens and $3.75 per 1M output tokens (reasoning tokens included). Cached input tokens are billed at 10% of the input price. Embeddings cost $0.15 per 1M tokens. These are the same prices Arize Phoenix uses, and per-turn costs were checked against Phoenix's own calculation: identical to the cent.

Measured on the live system (2026-11-30, eval runs):

| Unit | What happens | Measured cost |
|---|---|---|
| **Chat turn**, data-only (top 5 by ROAS, totals, counts) | 2 LLM calls, ~3-7k input and ~0.2-0.6k output tokens each | **$0.007-0.014** |
| **Chat turn**, cross-source (hooks vs guide, unapproved CTAs, video vs hooks) | 2-3 LLM calls with larger tool outputs (rules + rows) | **$0.017-0.023** |
| **Upload**, 2-page brand-guide PDF / 1-page brief | parse, chunk, one rule-extraction call, embeddings | **$0.010 / $0.013** |
| **Upload**, 32-second video | Gemini video analysis + embeddings | **$0.009** |
| **Whole eval run** (10 questions + judge) | | **~$0.12** |

Latency: 7-26 s per turn (time to first token 6-18 s, dominated by Gemini reasoning on the final answer).

Actual figures for every turn and upload are shown in the UI, on each trace's root span, in the `turns`/`llm_usage` tables, and in the eval summary (`eval/results/latest.json`).

## 11. Project layout

```
.
├── docker-compose.yml          # db, phoenix, migrate (one-shot), api, worker, web, mcp (profile)
├── Makefile                    # up / test / eval / seed / mcp / reset
├── .env.example                # copy to .env; never commit keys
├── .github/workflows/ci.yml    # tests, UI build, eval (when the secret is set)
├── docs/                       # QA_REPORT.md, DEPLOY_RAILWAY.md
├── sample_docs/                # fictional brand guide (PDF) and campaign brief (Markdown)
├── backend/
│   ├── Dockerfile, start.sh (single-container start: bootstrap + worker + API), requirements*.txt
│   ├── app/
│   │   ├── main.py             # FastAPI app: pool, tracing, checkpointer, graph
│   │   ├── mcp_server.py       # the same tools over MCP
│   │   ├── api/                # routes_uploads.py, routes_chat.py (SSE), deps.py, schemas.py
│   │   ├── agent/              # graph.py, runner.py, state.py, prompts.py, context.py, grounding.py
│   │   │   └── tools/          # ads.py (SQL tools), docs.py (search, rules, video), common.py
│   │   ├── ingestion/          # filetypes, parse_pdf, parse_text, chunker, enrich (rules), video, pipeline
│   │   ├── retrieval/          # embeddings, hybrid_search (pgvector + full-text + RRF), citations
│   │   ├── data/               # schema.sql, db pool, repos (ads, docs + job queue, conversations), metrics, periods
│   │   ├── observability/      # tracing (Phoenix/OpenInference), cost (token → USD)
│   │   └── core/               # config, LLM clients, errors
│   ├── worker/main.py          # background ingestion worker
│   ├── scripts/                # bootstrap (schema + checkpoints + seed), seed_ads, make_sample_docs
│   ├── eval/                   # questions.yaml, ground_truth.py, run_eval.py
│   └── tests/                  # test_unit.py, test_integration.py, fakes.py, conftest.py
└── frontend/                   # React + TypeScript (Vite), served by nginx (nginx.conf.template)
    └── src/                    # App.tsx, api.ts (SSE client), components/, types.ts, styles.css
```

## 12. API

| Method | Path | Notes |
|---|---|---|
| `GET` | `/api/health` | DB check; whether the LLM key is configured; model; today; upload limits; `inline_jobs` |
| `GET` | `/api/users` | demo tenants |
| `POST` | `/api/uploads` | multipart `file` (+ optional `conversation_id`) → `202` with a document |
| `GET` | `/api/uploads/{id}` | status, progress, stage, error, trace link |
| `GET` / `DELETE` | `/api/documents[/{id}]` | list / delete (cascades chunks and rules) |
| `POST` | `/api/jobs/run` | process the caller's next queued upload in this request (serverless hosts; returns `processed: null` when nothing is due) |
| `POST` / `GET` | `/api/conversations` | create / list (with cost) |
| `GET` | `/api/conversations/{id}` | turns with citations, cost, trace links, Phoenix session link |
| `POST` | `/api/conversations/{id}/messages` | SSE stream (default) or `?stream=false` for JSON |

All endpoints are scoped to the `X-User-Id` header (default `demo`).
