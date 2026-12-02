"""Data passed between the ingestion steps (parse -> chunk -> embed -> store)."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Paragraph:
    """A block of text with its location in the source document."""

    text: str
    section: str | None
    page: int | None = None  # 1-based, PDFs only
    line_start: int | None = None  # 1-based, text files only
    line_end: int | None = None


@dataclass
class ParsedDocument:
    kind: str  # "pdf" | "text"
    paragraphs: list[Paragraph]
    page_count: int | None = None
    line_count: int | None = None


@dataclass
class Chunk:
    ord: int
    text: str
    section: str | None
    page_start: int | None = None
    page_end: int | None = None
    line_start: int | None = None
    line_end: int | None = None
    start_s: float | None = None
    end_s: float | None = None
    paragraphs: list[Paragraph] = field(default_factory=list, repr=False)
