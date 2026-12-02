"""Conversation and chat endpoints.

``POST /api/conversations/{id}/messages`` streams Server-Sent Events by default
(``?stream=false`` returns one JSON body, used by the eval script). The turn
runs in its own task, so it finishes and is saved even if the client
disconnects mid-stream.
"""

from __future__ import annotations

import asyncio
import json
from collections import defaultdict
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sse_starlette.sse import EventSourceResponse

from app.agent.runner import run_turn
from app.api.deps import current_user, get_graph
from app.api.schemas import ConversationIn, MessageIn
from app.core.errors import NotFoundError
from app.data import conversations_repo
from app.observability.tracing import session_url, trace_url

router = APIRouter(prefix="/api/conversations", tags=["chat"])

# One turn at a time per conversation (single API process; see README limitations).
_locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
_background: set[asyncio.Task] = set()


async def _conversation_or_404(user_id: str, conversation_id: str) -> dict[str, Any]:
    try:
        return await conversations_repo.get_conversation(user_id, conversation_id)
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail="Conversation not found") from exc


@router.post("", status_code=201)
async def create_conversation(user_id: Annotated[str, Depends(current_user)], body: ConversationIn | None = None):
    conv = await conversations_repo.create_conversation(user_id, body.title if body else None)
    return {**conv, "session_url": session_url(conv["id"])}


@router.get("")
async def list_conversations(user_id: Annotated[str, Depends(current_user)]):
    return await conversations_repo.list_conversations(user_id)


@router.get("/{conversation_id}")
async def get_conversation(conversation_id: str, user_id: Annotated[str, Depends(current_user)]):
    conv = await _conversation_or_404(user_id, conversation_id)
    turns = await conversations_repo.list_turns(conversation_id)
    for t in turns:
        t["trace_url"] = trace_url(t.get("trace_id"))
    return {**conv, "turns": turns, "session_url": session_url(conversation_id)}


@router.post("/{conversation_id}/messages")
async def send_message(
    conversation_id: str,
    body: MessageIn,
    user_id: Annotated[str, Depends(current_user)],
    graph=Depends(get_graph),
    stream: Annotated[bool, Query()] = True,
):
    await _conversation_or_404(user_id, conversation_id)
    lock = _locks[conversation_id]
    if lock.locked():
        raise HTTPException(status_code=409, detail="This conversation is already answering a message.")

    queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()

    # An uncontended asyncio.Lock is acquired without yielding, so check-then-acquire cannot race.
    await lock.acquire()

    async def pump() -> None:
        try:
            async for event in run_turn(graph, user_id=user_id, conversation_id=conversation_id,
                                        message=body.message.strip()):
                await queue.put(event)
        except Exception as exc:  # run_turn handles its own errors; this is a last resort
            await queue.put({"event": "error", "data": {"message": f"Internal error: {type(exc).__name__}"}})
        finally:
            lock.release()
            await queue.put(None)

    task = asyncio.create_task(pump())
    _background.add(task)
    task.add_done_callback(_background.discard)

    if not stream:
        final: dict[str, Any] = {}
        while (event := await queue.get()) is not None:
            if event["event"] in ("done", "error"):
                final = event
        if final.get("event") == "error":
            return {"error": final["data"]["message"], **(final["data"].get("turn") or {})}
        return final.get("data", {}).get("turn", {})

    async def events():
        while (event := await queue.get()) is not None:
            yield {"event": event["event"], "data": json.dumps(event["data"], default=str)}

    return EventSourceResponse(events(), ping=15)
