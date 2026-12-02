"""FastAPI application: wires the database pool, tracing, the checkpointer and the graph."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from app.agent.graph import build_graph
from app.agent.guardrails import make_llm_classifier
from app.api import routes_chat, routes_uploads
from app.core.config import get_settings
from app.core.errors import ConfigError, NotFoundError
from app.data import conversations_repo
from app.data.db import close_pool, get_pool, open_pool
from app.observability.tracing import setup_tracing, shutdown_tracing

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("api")


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_tracing("api")
    settings = get_settings()
    pool = await open_pool(max_size=settings.db_pool_max)
    # Schema and checkpoint tables are created by scripts/bootstrap.py before the API starts.
    classifier = make_llm_classifier(settings.judge_model) if settings.guardrail_llm_check else None
    app.state.graph = build_graph(AsyncPostgresSaver(conn=pool), input_classifier=classifier)
    if not get_settings().google_api_key:
        log.warning("GEMINI_API_KEY is not set: uploads are accepted but processing and chat will fail.")
    yield
    await close_pool()
    shutdown_tracing()


# FastAPI's native HTTP tracing is off: each chat turn / upload is its own root trace in Phoenix,
# and health-check polling does not flood the trace list.
app = FastAPI(title="Creative Copilot", version="1.0.0", lifespan=lifespan, telemetry={"tracing": False})
app.add_middleware(
    CORSMiddleware,
    allow_origins=get_settings().cors_origin_list,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(routes_uploads.router)
app.include_router(routes_chat.router)


@app.exception_handler(NotFoundError)
async def not_found(_: Request, exc: NotFoundError):
    return JSONResponse(status_code=404, content={"detail": str(exc)})


@app.exception_handler(ConfigError)
async def config_error(_: Request, exc: ConfigError):
    return JSONResponse(status_code=503, content={"detail": str(exc)})


@app.get("/api/health")
async def health():
    async with get_pool().connection() as conn:
        await conn.execute("SELECT 1")
    settings = get_settings()
    return {
        "status": "ok",
        "llm_configured": bool(settings.google_api_key),
        "chat_model": settings.chat_model,
        "today": settings.today().isoformat(),
        "phoenix_url": settings.phoenix_public_url if settings.tracing_enabled else None,
        # Lets the UI check sizes before uploading, and drive processing when there is no worker.
        "max_upload_mb": settings.max_upload_mb,
        "max_video_mb": settings.max_video_mb,
        "inline_jobs": settings.inline_jobs,
    }


@app.get("/api/users")
async def users():
    return await conversations_repo.list_users()
