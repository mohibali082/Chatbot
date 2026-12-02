"""LangGraph state for one conversation (persisted by the Postgres checkpointer)."""

from __future__ import annotations

from typing import Annotated, Any, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages


class AgentState(TypedDict, total=False):
    # Full message history: human, AI (incl. tool calls) and tool results.
    messages: Annotated[list[AnyMessage], add_messages]
    # Ad IDs of the most recent ad result set, for follow-ups like "of those five".
    last_ad_ids: list[str]
    # Per-turn context loaded by the `prepare` node (date, data overview, user's documents).
    context: str
    # Per-turn result of the `finalize` node's number check.
    grounding: dict[str, Any]
    # Per-turn guardrail result (input or output guard), see app/agent/guardrails.py.
    guardrail: dict[str, Any]
