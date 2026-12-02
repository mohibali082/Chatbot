"""Plain-text and Markdown parsing that keeps line numbers and heading paths."""

from __future__ import annotations

import re

from app.core.errors import IngestionError
from app.ingestion.types import Paragraph, ParsedDocument

_MD_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
# "2. Voice and tone", "3.1 Hooks" - short numbered lines without a final period.
_NUMBERED_HEADING = re.compile(r"^(\d+(?:\.\d+)*)[.)]?\s+([A-Z][^.!?]{1,68})$")


def _heading(lines: list[str], index: int, allow_numbered: bool) -> tuple[int, str] | None:
    stripped = lines[index].strip()
    m = _MD_HEADING.match(stripped)
    if m:
        return len(m.group(1)), m.group(2).strip()
    if allow_numbered:
        # Only a numbered line standing on its own (blank lines around it) counts,
        # so ordinary numbered lists are not mistaken for headings.
        prev_blank = index == 0 or not lines[index - 1].strip()
        next_blank = index + 1 >= len(lines) or not lines[index + 1].strip()
        m = _NUMBERED_HEADING.match(stripped)
        if m and prev_blank and next_blank:
            return m.group(1).count(".") + 1, stripped
    return None


def parse_text(content: str) -> ParsedDocument:
    lines = content.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    md_levels = [len(m.group(1)) for line in lines if (m := _MD_HEADING.match(line.strip()))]
    has_markdown_headings = bool(md_levels)
    # A single top-level "# Title" names the whole document; leave it out of section paths.
    title_level = min(md_levels) if md_levels and md_levels.count(min(md_levels)) == 1 else None
    stack: list[tuple[int, str]] = []
    paragraphs: list[Paragraph] = []
    buffer: list[str] = []
    buffer_start = 0

    def flush(end_line: int) -> None:
        nonlocal buffer
        text = "\n".join(buffer).strip()
        if text:
            section = " > ".join(title for _, title in stack) or None
            paragraphs.append(Paragraph(text=text, section=section, line_start=buffer_start, line_end=end_line))
        buffer = []

    for number, line in enumerate(lines, start=1):
        heading = _heading(lines, number - 1, allow_numbered=not has_markdown_headings)
        if heading:
            flush(number - 1)
            level, title = heading
            if has_markdown_headings and level == title_level:
                stack = []
                continue
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, title))
            continue
        if not line.strip():
            flush(number - 1)
            continue
        if not buffer:
            buffer_start = number
        buffer.append(line.rstrip())
    flush(len(lines))

    if not paragraphs:
        raise IngestionError("The text file is empty.")
    return ParsedDocument(kind="text", paragraphs=paragraphs, line_count=len(lines))
