"""Runs one chat turn through the graph, streams events, traces it, and stores the result.

Event types yielded (also the SSE event names):
  trace       {"trace_id", "trace_url"}               sent first, so the UI can link the trace
  tool_call   {"name", "args"}                        the agent decided to call a tool
  tool_result {"name", "summary"}                     a tool finished
  token       {"text"}                                streamed answer text
  done        {turn row + citations + cost + links}   final answer, stored in the DB
  error       {"message", "turn"}                     the turn failed; stored with the error
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import AsyncIterator
from typing import Any

from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, ToolMessage
from openinference.instrumentation import using_metadata, using_session, using_user
from openinference.semconv.trace import OpenInferenceSpanKindValues, SpanAttributes

from app.agent.graph import current_turn, message_text
from app.agent.prompts import PROMPT_VERSION
from app.core.config import get_settings
from app.core.errors import describe_llm_error
from app.data import conversations_repo
from app.observability.cost import UsageTracker
from app.observability.tracing import (
    flush_tracing,
    mark_error,
    mark_ok,
    set_output,
    set_usage_attributes,
    span,
    trace_id_hex,
    trace_url,
)

log = logging.getLogger(__name__)

TURN_TIMEOUT_S = 240


def _tool_summary(message: ToolMessage) -> str:
    text = message_text(message)
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return text[:160]
    if "error" in data:
        return f"error: {data['error']}"
    for key, label in (("rows", "ads"), ("groups", "groups"), ("results", "passages"), ("rules", "rules")):
        if key in data:
            return f"{len(data[key])} {label}"
    return "ok"


_DOUBLE_BRACKETS = re.compile(r"\[\[([^\[\]]+)\]\]")


def normalize_citations(answer: str) -> str:
    """Models sometimes wrap a citation label (which already has brackets) in a second pair."""
    return _DOUBLE_BRACKETS.sub(r"[\1]", answer)


def collect_citations(turn_messages: list, answer: str) -> list[dict[str, Any]]:
    seen: dict[str, dict[str, Any]] = {}
    for m in turn_messages:
        if isinstance(m, ToolMessage) and isinstance(m.artifact, dict):
            for c in m.artifact.get("citations", []) or []:
                seen.setdefault(c["cite"], {**c, "cited": c["cite"] in answer})
    ordered = sorted(seen.values(), key=lambda c: (not c["cited"],))
    return ordered


def collect_tool_calls(turn_messages: list) -> list[dict[str, Any]]:
    calls = []
    for m in turn_messages:
        if isinstance(m, AIMessage) and m.tool_calls:
            calls.extend({"name": tc["name"], "args": tc.get("args", {})} for tc in m.tool_calls)
    return calls


async def run_turn(graph: Any, *, user_id: str, conversation_id: str, message: str) -> AsyncIterator[dict[str, Any]]:
    settings = get_settings()
    today = settings.today()
    tracker = UsageTracker(default_model=settings.chat_model)
    config: dict[str, Any] = {
        "configurable": {"thread_id": conversation_id, "user_id": user_id, "today": today.isoformat()},
        "callbacks": [tracker.handler],
        "recursion_limit": 4 * settings.agent_max_tool_rounds + 10,
        "run_name": "creative_copilot",
        "metadata": {"conversation_id": conversation_id, "prompt_version": PROMPT_VERSION},
    }
    started = time.perf_counter()
    answer: str | None = None
    error: str | None = None
    citations: list[dict[str, Any]] = []
    tool_calls: list[dict[str, Any]] = []
    grounding: dict[str, Any] | None = None

    metadata = {"conversation_id": conversation_id, "prompt_version": PROMPT_VERSION,
                "model": settings.chat_model, "today": today.isoformat()}
    with using_session(conversation_id), using_user(user_id), using_metadata(metadata), span(
        "chat_turn",
        OpenInferenceSpanKindValues.AGENT,
        input_value=message,
        attributes={SpanAttributes.SESSION_ID: conversation_id, SpanAttributes.USER_ID: user_id,
                    "copilot.prompt_version": PROMPT_VERSION, "copilot.model": settings.chat_model},
    ) as root:
        trace_id = trace_id_hex(root)
        yield {"event": "trace", "data": {"trace_id": trace_id, "trace_url": trace_url(trace_id)}}
        try:
            async with asyncio.timeout(TURN_TIMEOUT_S):
                async for mode, chunk in graph.astream(
                    {"messages": [HumanMessage(message)]}, config, stream_mode=["messages", "updates"]
                ):
                    if mode == "messages":
                        msg, meta = chunk
                        if meta.get("langgraph_node") == "agent" and isinstance(msg, AIMessageChunk):
                            text = message_text(msg)
                            if text:
                                yield {"event": "token", "data": {"text": text}}
                    elif mode == "updates":
                        for node, update in (chunk or {}).items():
                            for m in (update or {}).get("messages", []) if isinstance(update, dict) else []:
                                if node == "agent" and isinstance(m, AIMessage) and m.tool_calls:
                                    for tc in m.tool_calls:
                                        yield {"event": "tool_call", "data": {"name": tc["name"], "args": tc.get("args", {})}}
                                elif node == "tools" and isinstance(m, ToolMessage):
                                    yield {"event": "tool_result", "data": {"name": m.name, "summary": _tool_summary(m)}}

            state = await graph.aget_state(config)
            turn_messages = current_turn(state.values.get("messages", []))
            final = turn_messages[-1] if turn_messages else None
            answer = normalize_citations(message_text(final) if isinstance(final, AIMessage) else "")
            if not answer.strip():
                answer = "I could not produce an answer for this question. Please try rephrasing it."
            citations = collect_citations(turn_messages, answer)
            tool_calls = collect_tool_calls(turn_messages)
            grounding = state.values.get("grounding") or None
            set_output(root, answer)
            root.set_attribute("copilot.grounding_ok", bool((grounding or {}).get("ok", True)))
            guard = state.values.get("guardrail") or {}
            root.set_attribute("copilot.guardrail.triggered", bool(guard.get("blocked")))
            if guard.get("blocked"):
                root.set_attribute("copilot.guardrail.category", str(guard.get("category")))
                root.set_attribute("copilot.guardrail.source", str(guard.get("source")))
                root.set_attribute("copilot.guardrail.reason", str(guard.get("reason", ""))[:200])
            mark_ok(root)
        except Exception as exc:  # report, store, and keep the conversation usable
            log.exception("Chat turn failed")
            error = describe_llm_error(exc)
            mark_error(root, f"{type(exc).__name__}: {exc}")
            root.record_exception(exc)
            try:
                # Close the turn in the checkpoint so the next turn starts from a valid history.
                await graph.aupdate_state(config, {"messages": [AIMessage(f"(This request failed: {error})")]},
                                          as_node="finalize")
            except Exception:
                log.exception("Could not close the failed turn in the checkpoint")
        finally:
            set_usage_attributes(root, tracker.summary())

    latency_ms = int((time.perf_counter() - started) * 1000)
    turn = await conversations_repo.save_turn(
        conversation_id=conversation_id, user_id=user_id, question=message, answer=answer, error=error,
        citations=citations, tools_used=tool_calls, grounding=grounding, trace_id=trace_id,
        usage=tracker.calls, latency_ms=latency_ms,
    )
    turn["trace_url"] = trace_url(trace_id)
    await asyncio.to_thread(flush_tracing)  # the turn's spans are closed; send them before the response ends
    if error:
        yield {"event": "error", "data": {"message": error, "turn": turn}}
    else:
        yield {"event": "done", "data": {"turn": turn}}
