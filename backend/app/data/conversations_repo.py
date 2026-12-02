"""Users, conversations, turns and LLM usage records."""

from __future__ import annotations

import uuid
from typing import Any

from psycopg.types.json import Jsonb

from app.core.errors import NotFoundError
from app.data.db import get_pool
from app.data.docs_repo import _jsonable
from app.observability.cost import CallUsage


async def list_users() -> list[dict[str, Any]]:
    async with get_pool().connection() as conn:
        cur = await conn.execute("SELECT id, display_name FROM users ORDER BY id")
        return [dict(r) for r in await cur.fetchall()]


async def user_exists(user_id: str) -> bool:
    async with get_pool().connection() as conn:
        cur = await conn.execute("SELECT 1 FROM users WHERE id = %s", (user_id,))
        return await cur.fetchone() is not None


async def create_conversation(user_id: str, title: str | None = None) -> dict[str, Any]:
    conv_id = uuid.uuid4()
    async with get_pool().connection() as conn:
        cur = await conn.execute(
            "INSERT INTO conversations (id, user_id, title) VALUES (%s, %s, %s) RETURNING *",
            (conv_id, user_id, title),
        )
        return _jsonable(dict(await cur.fetchone()))


async def get_conversation(user_id: str, conversation_id: str) -> dict[str, Any]:
    try:
        uuid.UUID(conversation_id)
    except ValueError as exc:
        raise NotFoundError("Conversation not found") from exc
    async with get_pool().connection() as conn:
        cur = await conn.execute(
            """SELECT c.*, COALESCE(sum(t.cost_usd), 0) AS total_cost_usd,
                      COALESCE(sum(t.input_tokens + t.output_tokens), 0) AS total_tokens,
                      count(t.id) AS turn_count
               FROM conversations c LEFT JOIN turns t ON t.conversation_id = c.id
               WHERE c.id = %s AND c.user_id = %s
               GROUP BY c.id""",
            (conversation_id, user_id),
        )
        row = await cur.fetchone()
    if not row:
        raise NotFoundError("Conversation not found")
    return _jsonable(dict(row))


async def list_conversations(user_id: str) -> list[dict[str, Any]]:
    async with get_pool().connection() as conn:
        cur = await conn.execute(
            """SELECT c.id, c.title, c.created_at, c.updated_at,
                      COALESCE(sum(t.cost_usd), 0) AS total_cost_usd, count(t.id) AS turn_count
               FROM conversations c LEFT JOIN turns t ON t.conversation_id = c.id
               WHERE c.user_id = %s
               GROUP BY c.id ORDER BY c.updated_at DESC""",
            (user_id,),
        )
        return [_jsonable(dict(r)) for r in await cur.fetchall()]


async def list_turns(conversation_id: str) -> list[dict[str, Any]]:
    async with get_pool().connection() as conn:
        cur = await conn.execute(
            "SELECT * FROM turns WHERE conversation_id = %s ORDER BY id", (conversation_id,)
        )
        return [_jsonable(dict(r)) for r in await cur.fetchall()]


async def save_turn(
    *,
    conversation_id: str,
    user_id: str,
    question: str,
    answer: str | None,
    error: str | None,
    citations: list[dict[str, Any]],
    tools_used: list[dict[str, Any]],
    grounding: dict[str, Any] | None,
    trace_id: str | None,
    usage: list[CallUsage],
    latency_ms: int,
) -> dict[str, Any]:
    input_tokens = sum(u.input_tokens for u in usage)
    output_tokens = sum(u.output_tokens for u in usage)
    cost = sum(u.cost_usd for u in usage)
    async with get_pool().connection() as conn:
        async with conn.transaction():
            cur = await conn.execute(
                """INSERT INTO turns (conversation_id, user_id, question, answer, error, citations, tools_used,
                                      grounding, trace_id, input_tokens, output_tokens, cost_usd, latency_ms)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING *""",
                (conversation_id, user_id, question, answer, error, Jsonb(citations), Jsonb(tools_used),
                 Jsonb(grounding) if grounding is not None else None, trace_id,
                 input_tokens, output_tokens, cost, latency_ms),
            )
            turn = await cur.fetchone()
            await conn.execute(
                """UPDATE conversations
                   SET updated_at = now(), title = COALESCE(title, left(%s, 80))
                   WHERE id = %s""",
                (question, conversation_id),
            )
            await _insert_usage(conn, usage, user_id=user_id, conversation_id=conversation_id,
                                document_id=None, trace_id=trace_id, purpose="chat")
    return _jsonable(dict(turn))


async def record_usage(usage: list[CallUsage], *, user_id: str | None, conversation_id: str | None,
                       document_id: str | None, trace_id: str | None, purpose: str) -> None:
    async with get_pool().connection() as conn:
        await _insert_usage(conn, usage, user_id=user_id, conversation_id=conversation_id,
                            document_id=document_id, trace_id=trace_id, purpose=purpose)


async def _insert_usage(conn, usage: list[CallUsage], **kw: Any) -> None:
    if not usage:
        return
    async with conn.cursor() as cur:
        await cur.executemany(
            """INSERT INTO llm_usage (user_id, conversation_id, document_id, trace_id, purpose, model,
                                      input_tokens, output_tokens, cost_usd, latency_ms)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
            [
                (kw["user_id"], kw["conversation_id"], kw["document_id"], kw["trace_id"],
                 u.purpose or kw["purpose"], u.model, u.input_tokens, u.output_tokens, u.cost_usd, u.latency_ms)
                for u in usage
            ],
        )
