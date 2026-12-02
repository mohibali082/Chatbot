"""Application settings, loaded from environment variables (see .env.example)."""

from __future__ import annotations

import json
from datetime import date
from functools import lru_cache
from typing import Literal

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # --- Storage -----------------------------------------------------------
    database_url: str = "postgresql://copilot:copilot@db:5432/copilot"
    db_pool_max: int = 10
    # "disk": uploads go to UPLOAD_DIR (a volume shared by the API and the worker).
    # "db": uploads are stored in Postgres (documents.content), for hosts without a shared disk (Vercel).
    storage_backend: Literal["disk", "db"] = "disk"
    upload_dir: str = "/data/uploads"
    max_upload_mb: int = 20
    max_video_mb: int = 200

    # --- LLM provider (Google Gemini) -------------------------------------
    google_api_key: str = Field(default="", validation_alias=AliasChoices("GEMINI_API_KEY", "GOOGLE_API_KEY"))
    chat_model: str = "gemini-3.8-flash"
    ingest_model: str = "gemini-3.8-flash"
    video_model: str = "gemini-3.8-flash"
    judge_model: str = "gemini-3.5-flash-lite"
    embedding_model: str = "gemini-embedding-001"
    # Must match the vector(...) column size in app/data/schema.sql.
    embedding_dim: int = 768
    llm_temperature: float = 0.1
    llm_timeout_s: float = 120.0
    llm_max_retries: int = 4

    # Paid-tier list prices in USD per 1M tokens (input, output incl. reasoning), used to compute cost.
    # JSON object: {"<substring of model name>": [input_price, output_price]}.
    # The first matching key wins, so specific ids come before general fallbacks.
    # Values match Arize Phoenix's built-in price table (checked 2026-11-30).
    model_prices_json: str = (
        '{"gemini-embedding": [0.15, 0.0], '
        '"gemini-3.8-flash": [0.75, 3.75], "gemini-3.6-flash": [0.75, 3.75], '
        '"gemini-3.5-flash-lite": [0.30, 2.50], "gemini-3.5-flash": [1.50, 9.00], '
        '"gemini-2.5-flash-lite": [0.10, 0.40], "gemini-2.5-flash": [0.30, 2.50], '
        '"flash-lite": [0.30, 2.50], "flash": [0.75, 3.75]}'
    )

    # --- Agent -------------------------------------------------------------
    agent_max_tool_rounds: int = 6
    agent_history_turns: int = 12
    # Guardrails: a pattern check always runs; this adds a cheap LLM classifier (judge model) for
    # off-topic, harmful and reworded injection attempts. It fails open if the classifier errors.
    guardrail_llm_check: bool = True
    # Optional fixed "today" (YYYY-MM-DD) for reproducible demos and evals.
    app_today: date | None = None

    # --- Retrieval ---------------------------------------------------------
    retrieval_top_k: int = 6
    retrieval_candidates: int = 20
    # Vector hits below this cosine similarity are dropped unless they also match by keyword.
    # Calibrated for gemini-embedding-001 @768d: unrelated text scores ~0.52-0.53,
    # relevant passages ~0.60-0.70 (measured on the sample documents; see README).
    retrieval_min_similarity: float = 0.58
    chunk_max_chars: int = 1800
    chunk_overlap_chars: int = 250

    # --- Background worker -------------------------------------------------
    worker_poll_seconds: float = 1.0
    worker_concurrency: int = 2
    job_max_attempts: int = 3
    job_lock_timeout_s: int = 900
    # Serverless hosts have no always-on worker: the UI then calls POST /api/jobs/run while uploads
    # are queued, and the API processes them inside that request (same queue, retries and backoff).
    inline_jobs: bool = False

    # --- Observability (Arize Phoenix via OpenTelemetry) -------------------
    tracing_enabled: bool = True
    phoenix_collector_endpoint: str = "http://phoenix:6006/v1/traces"
    phoenix_public_url: str = "http://localhost:6006"
    phoenix_project: str = "creative-copilot"

    # --- API ---------------------------------------------------------------
    cors_origins: str = "http://localhost:3000,http://localhost:5173"

    def today(self) -> date:
        return self.app_today or date.today()

    @property
    def model_prices(self) -> list[tuple[str, float, float]]:
        raw = json.loads(self.model_prices_json)
        return [(key.lower(), float(v[0]), float(v[1])) for key, v in raw.items()]

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
