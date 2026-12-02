"""Persistence for uploaded documents, their chunks and extracted rules, and the job queue."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from psycopg.types.json import Jsonb

from app.core.errors import NotFoundError
from app.data.db import get_pool, to_pgvector

DOC_PUBLIC_COLUMNS = (
    "id, user_id, conversation_id, filename, mime_type, kind, size_bytes, status, stage, progress, "
    "error, doc_type, summary, page_count, duration_s, trace_id, cost_usd, created_at, updated_at"
)


def _jsonable(record: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in record.items():
        if isinstance(v, uuid.UUID):
            v = str(v)
        elif isinstance(v, Decimal):
            v = float(v)
        elif isinstance(v, datetime):
            v = v.isoformat()
        out[k] = v
    return out


# --- Documents ---------------------------------------------------------------


async def create_document_with_job(
    *,
    doc_id: uuid.UUID,
    user_id: str,
    conversation_id: uuid.UUID | None,
    filename: str,
    mime_type: str,
    kind: str,
    storage_path: str,
    size_bytes: int,
    max_attempts: int,
    content: bytes | None = None,
) -> dict[str, Any]:
    """``content`` holds the file bytes when STORAGE_BACKEND=db; otherwise the file is at ``storage_path``."""
    async with get_pool().connection() as conn:
        async with conn.transaction():
            cur = await conn.execute(
                f"""INSERT INTO documents (id, user_id, conversation_id, filename, mime_type, kind,
                                           storage_path, size_bytes, content, status, stage)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'queued', 'waiting for a worker')
                    RETURNING {DOC_PUBLIC_COLUMNS}""",
                (doc_id, user_id, conversation_id, filename, mime_type, kind, storage_path, size_bytes, content),
            )
            doc = await cur.fetchone()
            await conn.execute(
                "INSERT INTO jobs (document_id, kind, max_attempts) VALUES (%s, 'ingest', %s)",
                (doc_id, max_attempts),
            )
    return _jsonable(dict(doc))


async def get_document(user_id: str, doc_id: uuid.UUID | str) -> dict[str, Any]:
    async with get_pool().connection() as conn:
        cur = await conn.execute(
            f"SELECT {DOC_PUBLIC_COLUMNS} FROM documents WHERE id = %s AND user_id = %s",
            (str(doc_id), user_id),
        )
        row = await cur.fetchone()
    if not row:
        raise NotFoundError("Document not found")
    return _jsonable(dict(row))


async def get_document_internal(doc_id: uuid.UUID | str) -> dict[str, Any] | None:
    """Full row including storage path and analysis; for the worker only."""
    async with get_pool().connection() as conn:
        cur = await conn.execute("SELECT * FROM documents WHERE id = %s", (str(doc_id),))
        row = await cur.fetchone()
    return dict(row) if row else None


async def list_documents(user_id: str) -> list[dict[str, Any]]:
    async with get_pool().connection() as conn:
        cur = await conn.execute(
            f"SELECT {DOC_PUBLIC_COLUMNS} FROM documents WHERE user_id = %s ORDER BY created_at DESC",
            (user_id,),
        )
        return [_jsonable(dict(r)) for r in await cur.fetchall()]


async def delete_document(user_id: str, doc_id: uuid.UUID | str) -> str:
    """Delete a document (chunks, rules and jobs cascade). Returns its storage path."""
    async with get_pool().connection() as conn:
        cur = await conn.execute(
            "DELETE FROM documents WHERE id = %s AND user_id = %s RETURNING storage_path",
            (str(doc_id), user_id),
        )
        row = await cur.fetchone()
    if not row:
        raise NotFoundError("Document not found")
    return row["storage_path"]


async def update_document_progress(doc_id: uuid.UUID | str, *, status: str, stage: str, progress: int,
                                   error: str | None = None, trace_id: str | None = None) -> bool:
    """Update status; returns False if the document no longer exists (deleted meanwhile)."""
    async with get_pool().connection() as conn:
        cur = await conn.execute(
            """UPDATE documents
               SET status = %s, stage = %s, progress = %s, error = %s,
                   trace_id = COALESCE(%s, trace_id), updated_at = now()
               WHERE id = %s""",
            (status, stage, progress, error, trace_id, str(doc_id)),
        )
        return cur.rowcount > 0


@dataclass
class ChunkRecord:
    ord: int
    text: str
    section: str | None
    embedding: list[float]
    page_start: int | None = None
    page_end: int | None = None
    line_start: int | None = None
    line_end: int | None = None
    start_s: float | None = None
    end_s: float | None = None


@dataclass
class RuleRecord:
    ord: int
    rule: str
    category: str
    rule_ref: str | None = None
    section: str | None = None
    page: int | None = None
    line_start: int | None = None


async def save_ingestion_result(
    *,
    doc_id: uuid.UUID | str,
    user_id: str,
    chunks: list[ChunkRecord],
    rules: list[RuleRecord],
    doc_type: str,
    summary: str,
    page_count: int | None,
    duration_s: float | None,
    analysis: dict[str, Any] | None,
    cost_usd: float,
    stage: str = "ready",
) -> None:
    """Replace any previous chunks/rules and mark the document ready, atomically."""
    doc_id = str(doc_id)
    async with get_pool().connection() as conn:
        async with conn.transaction():
            await conn.execute("DELETE FROM chunks WHERE document_id = %s", (doc_id,))
            await conn.execute("DELETE FROM doc_rules WHERE document_id = %s", (doc_id,))
            async with conn.cursor() as cur:
                await cur.executemany(
                    """INSERT INTO chunks (document_id, user_id, ord, section, text, page_start, page_end,
                                           line_start, line_end, start_s, end_s, embedding)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::vector)""",
                    [
                        (doc_id, user_id, c.ord, c.section, c.text, c.page_start, c.page_end,
                         c.line_start, c.line_end, c.start_s, c.end_s, to_pgvector(c.embedding))
                        for c in chunks
                    ],
                )
                if rules:
                    await cur.executemany(
                        """INSERT INTO doc_rules (document_id, user_id, ord, rule_ref, rule, category,
                                                  section, page, line_start)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                        [
                            (doc_id, user_id, r.ord, r.rule_ref, r.rule, r.category, r.section, r.page, r.line_start)
                            for r in rules
                        ],
                    )
            await conn.execute(
                """UPDATE documents
                   SET status = 'ready', stage = %s, progress = 100, error = NULL,
                       doc_type = %s, summary = %s, page_count = %s, duration_s = %s,
                       analysis = %s, cost_usd = %s, updated_at = now()
                   WHERE id = %s""",
                (stage, doc_type, summary, page_count, duration_s,
                 Jsonb(analysis) if analysis is not None else None, cost_usd, doc_id),
            )


async def list_rules(user_id: str, document_id: str | None, category: str | None) -> list[dict[str, Any]]:
    clauses = ["r.user_id = %(user_id)s", "d.status = 'ready'"]
    params: dict[str, Any] = {"user_id": user_id}
    if document_id:
        clauses.append("r.document_id = %(document_id)s")
        params["document_id"] = document_id
    if category:
        clauses.append("r.category = %(category)s")
        params["category"] = category
    sql = f"""
        SELECT r.document_id, d.filename, d.kind, d.doc_type, r.rule_ref, r.rule, r.category,
               r.section, r.page, r.line_start
        FROM doc_rules r JOIN documents d ON d.id = r.document_id
        WHERE {' AND '.join(clauses)}
        ORDER BY d.created_at DESC, r.ord
    """
    async with get_pool().connection() as conn:
        cur = await conn.execute(sql, params)
        return [_jsonable(dict(r)) for r in await cur.fetchall()]


async def get_video_analysis(user_id: str, document_id: str | None) -> dict[str, Any] | None:
    sql = """SELECT id, filename, duration_s, analysis FROM documents
             WHERE user_id = %(user_id)s AND kind = 'video' AND status = 'ready'"""
    params: dict[str, Any] = {"user_id": user_id}
    if document_id:
        sql += " AND id = %(document_id)s"
        params["document_id"] = document_id
    sql += " ORDER BY created_at DESC LIMIT 1"
    async with get_pool().connection() as conn:
        cur = await conn.execute(sql, params)
        row = await cur.fetchone()
    if not row:
        return None
    out = _jsonable(dict(row))
    if isinstance(out.get("analysis"), str):
        out["analysis"] = json.loads(out["analysis"])
    return out


# --- Job queue ---------------------------------------------------------------


async def claim_job(lock_timeout_s: int, user_id: str | None = None) -> dict[str, Any] | None:
    """Atomically claim the next runnable job (only ``user_id``'s documents when given).

    Also reclaims jobs stuck in 'running' longer than the lock timeout (a worker
    crashed mid-job), so uploads survive restarts.
    """
    async with get_pool().connection() as conn:
        cur = await conn.execute(
            """
            UPDATE jobs SET status = 'running', locked_at = now(), attempts = attempts + 1, updated_at = now()
            WHERE id = (
                SELECT id FROM jobs
                WHERE ((status = 'queued' AND run_after <= now())
                       OR (status = 'running' AND locked_at < now() - make_interval(secs => %s)))
                  AND (%s::text IS NULL
                       OR document_id IN (SELECT id FROM documents WHERE user_id = %s))
                ORDER BY run_after, id
                FOR UPDATE SKIP LOCKED
                LIMIT 1
            )
            RETURNING id, document_id, kind, attempts, max_attempts
            """,
            (lock_timeout_s, user_id, user_id),
        )
        row = await cur.fetchone()
    return dict(row) if row else None


async def touch_job(job_id: int) -> None:
    """Heartbeat: refresh the lock of a job that is still running."""
    async with get_pool().connection() as conn:
        await conn.execute(
            "UPDATE jobs SET locked_at = now(), updated_at = now() WHERE id = %s AND status = 'running'",
            (job_id,),
        )


async def complete_job(job_id: int) -> None:
    async with get_pool().connection() as conn:
        await conn.execute(
            "UPDATE jobs SET status = 'done', locked_at = NULL, last_error = NULL, updated_at = now() WHERE id = %s",
            (job_id,),
        )


async def fail_job(job_id: int, error: str, *, retry_in_s: float | None) -> None:
    """Record a failure. With ``retry_in_s`` the job is re-queued, otherwise it fails permanently."""
    async with get_pool().connection() as conn:
        if retry_in_s is None:
            await conn.execute(
                "UPDATE jobs SET status = 'failed', locked_at = NULL, last_error = %s, updated_at = now() WHERE id = %s",
                (error, job_id),
            )
        else:
            await conn.execute(
                """UPDATE jobs SET status = 'queued', locked_at = NULL, last_error = %s,
                                  run_after = now() + make_interval(secs => %s), updated_at = now()
                   WHERE id = %s""",
                (error, retry_in_s, job_id),
            )
