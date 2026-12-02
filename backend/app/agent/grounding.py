"""Post-answer check: is every number in the answer present in a tool result?

This does not block the answer. It flags figures the model may have made up
or computed itself, so they show in the UI and in the trace (``finalize`` node).
"""

from __future__ import annotations

import re
from typing import Any

# Things that look like numbers but are not metrics.
_STRIP_PATTERNS = [
    re.compile(r"\[[^\]]*\]"),                       # citations [file, p.3, §2]
    re.compile(r"\b[A-Z]{1,5}-\d+\b"),               # ad IDs such as AD-0012
    re.compile(r"\b\d{4}-\d{2}-\d{2}\b"),            # ISO dates
    re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?\b"),     # timestamps
    re.compile(r"§\s*[\d.]+"),                       # section numbers
    re.compile(r"\b(?:p|pp|page|pages|line|lines)\.?\s*\d+(?:\s*-\s*\d+)?", re.I),
]
_NUMBER = re.compile(r"(?<![\w.])(\d[\d,]*(?:\.\d+)?)(\s*%)?")


def _to_float(raw: str) -> float | None:
    try:
        return float(raw.replace(",", ""))
    except ValueError:
        return None


def extract_numbers(text: str) -> list[tuple[str, float]]:
    """Numbers worth checking: decimals, percentages and integers >= 100 that are not years."""
    for pattern in _STRIP_PATTERNS:
        text = pattern.sub(" ", text)
    found: list[tuple[str, float]] = []
    for match in _NUMBER.finditer(text):
        raw, pct = match.group(1).rstrip(",."), match.group(2)
        value = _to_float(raw)
        if value is None:
            continue
        is_integer = "." not in raw
        if is_integer and not pct and (value < 100 or (1900 <= value <= 2100 and "," not in raw)):
            continue
        found.append((raw + (pct or "").strip(), value))
    return found


def source_numbers(texts: list[str]) -> list[float]:
    values: list[float] = []
    for text in texts:
        for match in re.finditer(r"-?\d+(?:\.\d+)?", text.replace(",", "")):
            value = _to_float(match.group(0))
            if value is not None:
                values.append(abs(value))
    return values


def _supported(value: float, sources: list[float]) -> bool:
    return any(abs(value - s) <= max(0.051, 0.006 * abs(s)) for s in sources)


def check_numbers(answer: str, tool_outputs: list[str], user_texts: list[str] | None = None) -> dict[str, Any]:
    sources = source_numbers(tool_outputs + (user_texts or []))
    numbers = extract_numbers(answer)
    unsupported = [raw for raw, value in numbers if not _supported(value, sources)]
    return {
        "checked": len(numbers),
        "unsupported": sorted(set(unsupported)),
        "ok": not unsupported,
    }
