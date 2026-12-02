"""Ingestion pipeline run by the background worker for one uploaded document.

    text/PDF:  parse -> chunk -> embed -> extract rules + summary -> store
    video:     Gemini File API -> structured analysis -> timestamped chunks -> embed -> store

The whole run is one trace (``ingest_document``) with a span per step. If the
upload was made inside a conversation, the trace shares that conversation's
session id.
"""

from __future__ import annotations

import asyncio
import logging
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from openinference.instrumentation import using_session, using_user
from openinference.semconv.trace import OpenInferenceSpanKindValues, SpanAttributes
from psycopg.errors import ForeignKeyViolation

from app.core.config import get_settings
from app.core.errors import DocumentDeletedError, IngestionError
from app.data import conversations_repo, docs_repo
from app.data.docs_repo import ChunkRecord, RuleRecord
from app.ingestion.chunker import chunk_paragraphs, embedding_text
from app.ingestion.enrich import enrich_document
from app.ingestion.filetypes import decode_text
from app.ingestion.parse_pdf import parse_pdf
from app.ingestion.parse_text import parse_text
from app.ingestion.types import Chunk, ParsedDocument
from app.ingestion.video import analyse_video, video_chunks
from app.observability.cost import UsageTracker
from app.observability.tracing import set_output, set_usage_attributes, span, trace_id_hex
from app.retrieval.embeddings import get_embedder

log = logging.getLogger(__name__)


def _parse(path: str, kind: str) -> ParsedDocument:
    if kind == "pdf":
        return parse_pdf(path)
    if kind == "text":
        return parse_text(decode_text(Path(path).read_bytes()))
    raise IngestionError(f"Unsupported document kind: {kind}")


@contextmanager
def _local_file(doc: dict) -> Iterator[str]:
    """Path to the upload on local disk. With STORAGE_BACKEND=db the bytes live in Postgres:
    write them to a temporary file (the PDF parser and the Gemini file upload need a path)."""
    content = doc.get("content")
    if content is None:
        yield doc["storage_path"]
        return
    with tempfile.NamedTemporaryFile(suffix=Path(doc["filename"]).suffix.lower(), delete=False) as tmp:
        tmp.write(content)
    try:
        yield tmp.name
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def _to_records(chunks: list[Chunk], vectors: list[list[float]]) -> list[ChunkRecord]:
    return [
        ChunkRecord(ord=c.ord, text=c.text, section=c.section, embedding=v, page_start=c.page_start,
                    page_end=c.page_end, line_start=c.line_start, line_end=c.line_end,
                    start_s=c.start_s, end_s=c.end_s)
        for c, v in zip(chunks, vectors, strict=True)
    ]


async def ingest_document(doc_id: str) -> None:
    doc = await docs_repo.get_document_internal(doc_id)
    if doc is None:
        log.info("Document %s no longer exists; skipping", doc_id)
        return
    tracker = UsageTracker(default_model=get_settings().ingest_model)
    session_id = str(doc["conversation_id"]) if doc["conversation_id"] else f"upload-{doc_id}"

    trace_id: str | None = None
    try:
        with _local_file(doc) as path:
            trace_id = await _run({**doc, "storage_path": path}, doc_id, session_id, tracker)
    finally:
        # Record spend even when ingestion fails half-way: those calls still cost money.
        await conversations_repo.record_usage(
            tracker.calls, user_id=doc["user_id"],
            conversation_id=str(doc["conversation_id"]) if doc["conversation_id"] else None,
            document_id=str(doc_id), trace_id=trace_id, purpose="ingest",
        )


async def _run(doc: dict, doc_id: str, session_id: str, tracker: UsageTracker) -> str | None:
    settings = get_settings()
    user_id = doc["user_id"]
    filename = doc["filename"]
    with using_session(session_id), using_user(user_id), span(
        "ingest_document",
        OpenInferenceSpanKindValues.CHAIN,
        input_value={"document_id": str(doc_id), "filename": filename, "kind": doc["kind"],
                     "size_bytes": doc["size_bytes"]},
        attributes={SpanAttributes.SESSION_ID: session_id, SpanAttributes.USER_ID: user_id,
                    "document.id": str(doc_id)},
    ) as root:
        trace_id = trace_id_hex(root)

        async def progress(stage: str, pct: int) -> None:
            # Called before every costly step: stop early if the user deleted the document.
            if not await docs_repo.update_document_progress(doc_id, status="processing", stage=stage,
                                                            progress=pct, trace_id=trace_id):
                raise DocumentDeletedError(f"Document {doc_id} was deleted during processing ({stage}).")

        final_stage = "ready"
        page_count = None
        duration_s = None
        analysis_json = None
        rules: list[RuleRecord] = []

        if doc["kind"] == "video":
            await progress("uploading video to Gemini", 10)
            analysis = await analyse_video(doc["storage_path"], doc["mime_type"], tracker)
            chunks = video_chunks(analysis)
            doc_type, summary = "video_ad", analysis.summary
            duration_s = analysis.duration_s
            analysis_json = analysis.model_dump()
            await progress("embedding", 75)
        else:
            await progress("parsing", 10)
            with span("parse", OpenInferenceSpanKindValues.CHAIN, input_value={"kind": doc["kind"]}) as s:
                parsed = await asyncio.to_thread(_parse, doc["storage_path"], doc["kind"])
                page_count = parsed.page_count
                set_output(s, {"paragraphs": len(parsed.paragraphs), "pages": parsed.page_count,
                               "lines": parsed.line_count})
            await progress("chunking", 25)
            with span("chunk", OpenInferenceSpanKindValues.CHAIN) as s:
                chunks = chunk_paragraphs(parsed.paragraphs, settings.chunk_max_chars, settings.chunk_overlap_chars)
                set_output(s, [{"ord": c.ord, "section": c.section, "pages": [c.page_start, c.page_end],
                                "lines": [c.line_start, c.line_end], "chars": len(c.text)} for c in chunks])
            await progress("extracting rules and summary", 40)
            enrichment = await enrich_document(filename, parsed, tracker)
            doc_type, summary = enrichment.doc_type, enrichment.summary
            if not getattr(enrichment, "rules_complete", True):
                final_stage = "ready (some rules could not be extracted; search covers the full text)"
            rules = [
                RuleRecord(ord=i, rule=r.rule, category=r.category, rule_ref=r.rule_ref,
                           section=r.section, page=r.page, line_start=r.line)
                for i, r in enumerate(enrichment.rules)
            ]
            await progress("embedding", 70)

        if not chunks:
            raise IngestionError("Nothing to index in this document.")
        vectors = await get_embedder().embed_documents([embedding_text(filename, c) for c in chunks], tracker)
        await progress("saving", 95)
        try:
            await docs_repo.save_ingestion_result(
                doc_id=doc_id, user_id=user_id, chunks=_to_records(chunks, vectors), rules=rules,
                doc_type=doc_type, summary=summary, page_count=page_count, duration_s=duration_s,
                analysis=analysis_json, cost_usd=tracker.total_cost_usd, stage=final_stage,
            )
        except ForeignKeyViolation as exc:  # deleted in the instant between the check and the save
            raise DocumentDeletedError(f"Document {doc_id} was deleted during processing (saving).") from exc
        set_usage_attributes(root, tracker.summary())
        set_output(root, {"doc_type": doc_type, "chunks": len(chunks), "rules": len(rules),
                          "cost_usd": tracker.total_cost_usd})
    return trace_id
