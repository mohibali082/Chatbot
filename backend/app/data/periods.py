"""Resolve relative time periods ("last month") into explicit date ranges.

This is done in code, not by the LLM, so "last month" always means the same
thing and the resolved range is visible in the tool output and the trace.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Literal

Period = Literal["last_month", "this_month", "last_7_days", "last_30_days", "last_90_days", "all_time"]


def first_of_month(d: date) -> date:
    return d.replace(day=1)


def resolve_period(period: Period, today: date) -> tuple[date | None, date | None]:
    """Return an inclusive (start, end) range. ``all_time`` returns (None, None)."""
    if period == "last_month":
        end = first_of_month(today) - timedelta(days=1)
        return first_of_month(end), end
    if period == "this_month":
        return first_of_month(today), today
    if period == "last_7_days":
        return today - timedelta(days=6), today
    if period == "last_30_days":
        return today - timedelta(days=29), today
    if period == "last_90_days":
        return today - timedelta(days=89), today
    if period == "all_time":
        return None, None
    raise ValueError(f"Unknown period: {period}")
