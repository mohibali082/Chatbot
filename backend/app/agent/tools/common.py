"""Helpers shared by the agent tools.

The user and the date come from the graph's RunnableConfig, never from LLM
arguments, so the model cannot query another user's data.
"""

from __future__ import annotations

import json
from datetime import date
from typing import Any

from langchain_core.runnables import RunnableConfig

from app.core.config import get_settings


def user_id_from(config: RunnableConfig) -> str:
    user_id = (config.get("configurable") or {}).get("user_id")
    if not user_id:
        raise RuntimeError("user_id missing from the graph config")
    return str(user_id)


def today_from(config: RunnableConfig) -> date:
    raw = (config.get("configurable") or {}).get("today")
    return date.fromisoformat(raw) if raw else get_settings().today()


def to_json(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, default=str)


def tool_error(message: str) -> tuple[str, dict[str, Any]]:
    """An error the model can read and recover from (wrong argument, unknown ID ...)."""
    return to_json({"error": message}), {}
