"""Section-aware chunking.

Paragraphs are packed into chunks of at most ``max_chars``, never crossing a
section boundary, so each chunk has one section and a tight page/line range
for its citation. When a section has to be split, the last paragraph is
repeated at the start of the next chunk (if short enough) for continuity.
"""

from __future__ import annotations

import re
from itertools import groupby

from app.ingestion.types import Chunk, Paragraph

_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


def _split_long(paragraph: Paragraph, max_chars: int) -> list[Paragraph]:
    if len(paragraph.text) <= max_chars:
        return [paragraph]
    pieces: list[str] = []
    current = ""
    for sentence in _SENTENCE_END.split(paragraph.text):
        while len(sentence) > max_chars:  # one very long "sentence": hard split on whitespace
            cut = sentence.rfind(" ", 0, max_chars)
            cut = cut if cut > max_chars // 2 else max_chars
            if current:
                pieces.append(current)
                current = ""
            pieces.append(sentence[:cut].strip())
            sentence = sentence[cut:].strip()
        if len(current) + len(sentence) + 1 > max_chars and current:
            pieces.append(current)
            current = sentence
        else:
            current = f"{current} {sentence}".strip()
    if current:
        pieces.append(current)
    return [
        Paragraph(text=p, section=paragraph.section, page=paragraph.page,
                  line_start=paragraph.line_start, line_end=paragraph.line_end)
        for p in pieces if p
    ]


def _make_chunk(ord_: int, paras: list[Paragraph]) -> Chunk:
    pages = [p.page for p in paras if p.page is not None]
    starts = [p.line_start for p in paras if p.line_start is not None]
    ends = [p.line_end for p in paras if p.line_end is not None]
    return Chunk(
        ord=ord_,
        text="\n\n".join(p.text for p in paras),
        section=paras[0].section,
        page_start=min(pages) if pages else None,
        page_end=max(pages) if pages else None,
        line_start=min(starts) if starts else None,
        line_end=max(ends) if ends else None,
        paragraphs=list(paras),
    )


def chunk_paragraphs(paragraphs: list[Paragraph], max_chars: int = 1800, overlap_chars: int = 250) -> list[Chunk]:
    chunks: list[Chunk] = []
    for _, group in groupby(paragraphs, key=lambda p: p.section):
        pieces = [piece for p in group for piece in _split_long(p, max_chars)]
        current: list[Paragraph] = []
        size = 0
        for para in pieces:
            added = len(para.text) + (2 if current else 0)
            if current and size + added > max_chars:
                chunks.append(_make_chunk(len(chunks), current))
                tail = current[-1]
                carry = len(tail.text) <= overlap_chars and len(tail.text) + len(para.text) + 2 <= max_chars
                current = [tail] if carry else []
                size = len(tail.text) if carry else 0
                added = len(para.text) + (2 if current else 0)
            current.append(para)
            size += added
        if current:
            chunks.append(_make_chunk(len(chunks), current))
    return chunks


def embedding_text(filename: str, chunk: Chunk) -> str:
    """Text sent to the embedding model: the section title gives short chunks context."""
    header = f"{filename} | {chunk.section}" if chunk.section else filename
    return f"{header}\n{chunk.text}"
