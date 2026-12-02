"""PDF parsing with PyMuPDF that keeps page numbers and section headings.

Headings are detected from font size (larger than body text) or from short,
fully bold lines. Their nesting gives each paragraph a section path such as
"3 Hooks", which is what citations point to. Repeated page headers/footers are
removed, and ligatures are normalised so keyword search works.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass

import pymupdf

from app.core.errors import IngestionError
from app.ingestion.types import Paragraph, ParsedDocument

_BOLD_FLAG = 16
log = logging.getLogger(__name__)


# Running headers/footers are only looked for in the top and bottom margins of a page.
_MARGIN_FRACTION = 0.07


@dataclass
class _Line:
    text: str
    size: float
    bold: bool
    y0: float = 0.0
    y1: float = 0.0


@dataclass
class _Block:
    page: int
    lines: list[_Line]
    page_height: float = 0.0

    @property
    def in_margin(self) -> bool:
        """True if the block sits entirely in the top or bottom margin of its page."""
        if not self.page_height:
            return False
        top = min(ln.y0 for ln in self.lines)
        bottom = max(ln.y1 for ln in self.lines)
        h = self.page_height
        return bottom <= h * _MARGIN_FRACTION or top >= h * (1 - _MARGIN_FRACTION)

    @property
    def text(self) -> str:
        return _join_lines([ln.text for ln in self.lines])

    @property
    def size(self) -> float:
        return max(ln.size for ln in self.lines)


def _join_lines(lines: list[str]) -> str:
    out = ""
    for line in lines:
        line = line.strip()
        if not line:
            continue
        if not out:
            out = line
        elif out.endswith("-") and not out.endswith(" -"):
            out = out[:-1] + line  # re-join hyphenated words
        else:
            out += " " + line
    return re.sub(r"\s+", " ", out).strip()


def _read_blocks(doc: pymupdf.Document) -> list[_Block]:
    blocks: list[_Block] = []
    for page_no, page in enumerate(doc, start=1):
        data = page.get_text("dict", sort=True)
        height = float(page.rect.height)
        for block in data.get("blocks", []):
            if block.get("type") != 0:
                continue
            lines: list[_Line] = []
            for line in block.get("lines", []):
                spans = [s for s in line.get("spans", []) if s.get("text", "").strip()]
                if not spans:
                    continue
                # NFKC turns ligatures such as the "fi" ligature into plain letters.
                text = unicodedata.normalize("NFKC", "".join(s["text"] for s in line["spans"])).strip()
                size = round(max(s["size"] for s in spans), 1)
                bold = all((s.get("flags", 0) & _BOLD_FLAG) or "bold" in s.get("font", "").lower() for s in spans)
                y0, y1 = float(line["bbox"][1]), float(line["bbox"][3])
                lines.append(_Line(text=text, size=size, bold=bold, y0=y0, y1=y1))
            if lines:
                blocks.append(_Block(page=page_no, lines=lines, page_height=height))
    return blocks


def _split_mixed_blocks(blocks: list[_Block], body: float) -> list[_Block]:
    """Split blocks where large (heading-size) and body-size lines are mixed.

    Some PDF writers put a heading and the text under it in one text block; without
    this split the heading would be treated as body text and its section lost.
    """
    out: list[_Block] = []
    for block in blocks:
        run: list[_Line] = []
        run_large: bool | None = None
        for line in block.lines:
            large = line.size >= body * 1.15
            if run and large != run_large:
                out.append(_Block(page=block.page, lines=run, page_height=block.page_height))
                run = []
            run.append(line)
            run_large = large
        if run:
            out.append(_Block(page=block.page, lines=run, page_height=block.page_height))
    return out


def _footer_key(text: str) -> str:
    return re.sub(r"\d+", "#", text.lower())


def _drop_running_headers(blocks: list[_Block], page_count: int, body: float) -> list[_Block]:
    """Remove running headers/footers: small text (not larger than body text) in the top/bottom
    page margin that repeats on (nearly) every page, ignoring digits (page numbers).
    Headings (larger font) and text in the body of the page are never removed, so numbered
    headings like "Chapter 1", "Chapter 2" survive."""
    if page_count < 2:
        return blocks

    def candidate(b: _Block) -> bool:
        return b.in_margin and b.size <= body * 1.05

    pages_by_key: dict[str, set[int]] = {}
    for b in blocks:
        if candidate(b):
            pages_by_key.setdefault(_footer_key(b.text), set()).add(b.page)
    min_pages = page_count if page_count <= 3 else max(3, int(0.6 * page_count))
    repeated = {k for k, pages in pages_by_key.items() if len(pages) >= min_pages and len(k) <= 150}
    return [b for b in blocks if not (candidate(b) and _footer_key(b.text) in repeated)]


def _body_size(blocks: list[_Block]) -> float:
    weights: Counter[float] = Counter()
    for b in blocks:
        for ln in b.lines:
            weights[ln.size] += len(ln.text)
    return weights.most_common(1)[0][0] if weights else 10.0


def _is_heading(block: _Block, body: float) -> bool:
    text = block.text
    if len(text) > 120 or len(block.lines) > 3:
        return False
    if block.size >= body * 1.15:
        return True
    return all(ln.bold for ln in block.lines) and len(text) <= 80 and not text.endswith((".", ":", ";", ","))


def parse_pdf(path: str) -> ParsedDocument:
    try:
        doc = pymupdf.open(path)
    except Exception as exc:  # corrupt or unreadable file
        # The user-facing message must not expose server paths; the cause is logged.
        log.warning("Could not open PDF %s: %s", path, exc)
        raise IngestionError("The file could not be read as a PDF (it may be corrupted).") from exc
    try:
        if doc.needs_pass:
            raise IngestionError("The PDF is password protected.")
        page_count = doc.page_count
        raw_blocks = _read_blocks(doc)
    finally:
        doc.close()

    body = _body_size(raw_blocks)
    blocks = _drop_running_headers(_split_mixed_blocks(raw_blocks, body), page_count, body)
    if sum(len(b.text) for b in blocks) < 20:
        raise IngestionError("The PDF has no extractable text (it may be scanned; OCR is not supported).")

    heading_flags = [_is_heading(b, body) for b in blocks]
    heading_sizes = sorted({b.size for b, h in zip(blocks, heading_flags) if h}, reverse=True)
    level_of = {size: i for i, size in enumerate(heading_sizes)}

    # A top-level heading that occurs once (the document title) is left out of section paths.
    top_count = sum(1 for b, h in zip(blocks, heading_flags) if h and b.size == heading_sizes[0]) if heading_sizes else 0
    skip_top = top_count == 1 and len(heading_sizes) > 1

    stack: list[tuple[int, str]] = []
    paragraphs: list[Paragraph] = []
    for block, is_heading in zip(blocks, heading_flags):
        if is_heading:
            level = level_of[block.size]
            if skip_top and level == 0:
                stack = []
                continue
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, block.text))
            continue
        section = " > ".join(title for _, title in stack) or None
        paragraphs.append(Paragraph(text=block.text, section=section, page=block.page))

    if not paragraphs:
        raise IngestionError("The PDF contains headings only; no body text was found.")
    return ParsedDocument(kind="pdf", paragraphs=paragraphs, page_count=page_count)
