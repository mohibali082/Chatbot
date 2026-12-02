"""Upload endpoints.

Files are stored on a shared volume (STORAGE_BACKEND=disk) or in Postgres (STORAGE_BACKEND=db).
Processing happens in the background worker, or, on serverless hosts, in ``POST /api/jobs/run``.
"""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import JSONResponse

from app.api.deps import current_user
from app.core.config import get_settings
from app.core.errors import IngestionError, NotFoundError
from app.data import conversations_repo, docs_repo
from app.ingestion.filetypes import detect_kind, safe_filename
from app.ingestion.jobs import process_one
from app.observability.tracing import flush_tracing, trace_url

router = APIRouter(prefix="/api", tags=["uploads"])

_READ_SIZE = 1024 * 1024
DB_STORAGE_PREFIX = "db://"


def _with_links(doc: dict) -> dict:
    return {**doc, "trace_url": trace_url(doc.get("trace_id"))}


@router.post("/uploads", status_code=202)
async def upload(
    user_id: Annotated[str, Depends(current_user)],
    file: Annotated[UploadFile, File(description="PDF, text/Markdown or video file")],
    conversation_id: Annotated[str | None, Form()] = None,
):
    settings = get_settings()
    filename = safe_filename(file.filename)
    head = await file.read(64)
    try:
        kind, mime_type = detect_kind(filename, head)
    except IngestionError as exc:
        raise HTTPException(status_code=415, detail=str(exc)) from exc

    conv_uuid = None
    if conversation_id:
        try:
            conv = await conversations_repo.get_conversation(user_id, conversation_id)
        except NotFoundError as exc:
            raise HTTPException(status_code=404, detail="Conversation not found") from exc
        conv_uuid = uuid.UUID(conv["id"])

    limit_mb = settings.max_video_mb if kind == "video" else settings.max_upload_mb
    limit = limit_mb * 1024 * 1024
    too_large = HTTPException(status_code=413, detail=f"File is larger than {limit_mb} MB.")
    doc_id = uuid.uuid4()
    suffix = Path(filename).suffix.lower()

    if settings.storage_backend == "db":  # no shared disk (serverless): keep the bytes in Postgres
        content = bytearray(head)
        while chunk := await file.read(_READ_SIZE):
            content += chunk
            if len(content) > limit:
                raise too_large
        if not content:
            raise HTTPException(status_code=400, detail="The file is empty.")
        if len(content) > limit:
            raise too_large
        doc = await docs_repo.create_document_with_job(
            doc_id=doc_id, user_id=user_id, conversation_id=conv_uuid, filename=filename, mime_type=mime_type,
            kind=kind, storage_path=f"{DB_STORAGE_PREFIX}{doc_id}{suffix}", size_bytes=len(content),
            max_attempts=settings.job_max_attempts, content=bytes(content),
        )
        return JSONResponse(status_code=202, content=_with_links(doc))

    target_dir = Path(settings.upload_dir) / user_id
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{doc_id}{suffix}"

    size = 0
    try:
        with target.open("wb") as out:
            out.write(head)
            size = len(head)
            while chunk := await file.read(_READ_SIZE):
                size += len(chunk)
                if size > limit:
                    raise too_large
                await asyncio.to_thread(out.write, chunk)  # keep the event loop free for big videos
        if size == 0:
            raise HTTPException(status_code=400, detail="The file is empty.")
    except HTTPException:
        target.unlink(missing_ok=True)
        raise

    doc = await docs_repo.create_document_with_job(
        doc_id=doc_id, user_id=user_id, conversation_id=conv_uuid, filename=filename, mime_type=mime_type,
        kind=kind, storage_path=str(target), size_bytes=size, max_attempts=settings.job_max_attempts,
    )
    return JSONResponse(status_code=202, content=_with_links(doc))


@router.get("/uploads/{document_id}")
async def upload_status(document_id: uuid.UUID, user_id: Annotated[str, Depends(current_user)]):
    try:
        return _with_links(await docs_repo.get_document(user_id, document_id))
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail="Document not found") from exc


@router.get("/documents")
async def list_documents(user_id: Annotated[str, Depends(current_user)]):
    return [_with_links(d) for d in await docs_repo.list_documents(user_id)]


@router.delete("/documents/{document_id}", status_code=204)
async def delete_document(document_id: uuid.UUID, user_id: Annotated[str, Depends(current_user)]):
    try:
        path = await docs_repo.delete_document(user_id, document_id)
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail="Document not found") from exc
    if not path.startswith(DB_STORAGE_PREFIX):  # bytes stored in the row are deleted with it
        Path(path).unlink(missing_ok=True)


@router.post("/jobs/run")
async def run_next_job(user_id: Annotated[str, Depends(current_user)]):
    """Process the caller's next queued upload inside this request, then return.

    For serverless hosts (INLINE_JOBS=true) where no background worker runs: the UI calls this
    while an upload is queued. It uses the worker's queue, so claiming is atomic, a job is never
    processed twice, and failures are retried with the same backoff. Returns ``processed: null``
    when nothing is due.
    """
    settings = get_settings()
    job = await docs_repo.claim_job(settings.job_lock_timeout_s, user_id=user_id)
    if job is None:
        return {"processed": None}
    try:
        await process_one(job)
    finally:
        await asyncio.to_thread(flush_tracing)  # send spans before a serverless instance is frozen
    doc_id = str(job["document_id"])
    try:
        document = _with_links(await docs_repo.get_document(user_id, doc_id))
    except NotFoundError:  # deleted while it was processed
        document = None
    return {"processed": doc_id, "document": document}
