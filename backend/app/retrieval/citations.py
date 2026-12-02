"""Human-readable citation labels, shared by retrieval, rules and the UI."""

from __future__ import annotations

from typing import Any


def _ts(seconds: Any) -> str:
    total = max(0, int(round(float(seconds or 0))))
    return f"{total // 60:02d}:{total % 60:02d}"


def location_label(*, page_start: Any = None, page_end: Any = None, line_start: Any = None,
                   line_end: Any = None, start_s: Any = None, end_s: Any = None) -> str | None:
    if page_start is not None:
        return f"p.{page_start}" if page_end in (None, page_start) else f"pp.{page_start}-{page_end}"
    if line_start is not None:
        return f"line {line_start}" if line_end in (None, line_start) else f"lines {line_start}-{line_end}"
    if start_s is not None:
        return f"{_ts(start_s)}" if end_s in (None, start_s) else f"{_ts(start_s)}-{_ts(end_s)}"
    return None


def cite(filename: str, section: str | None = None, **location: Any) -> str:
    """E.g. ``[brand_guide.pdf, p.3, §3 Hooks]`` or ``[ad.mp4, 00:05-00:12]``."""
    parts = [filename]
    loc = location_label(**location)
    if loc:
        parts.append(loc)
    if section and section not in {"Segment"}:
        parts.append(f"§{section}")
    return "[" + ", ".join(parts) + "]"
