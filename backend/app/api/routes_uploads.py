"""Upload endpoints. Files are stored on a shared volume; processing happens in the worker."""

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
from app.observability.tracing import trace_url

router = APIRouter(prefix="/api", tags=["uploads"])

_READ_SIZE = 1024 * 1024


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
    doc_id = uuid.uuid4()
    target_dir = Path(settings.upload_dir) / user_id
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{doc_id}{Path(filename).suffix.lower()}"

    size = 0
    try:
        with target.open("wb") as out:
            out.write(head)
            size = len(head)
            while chunk := await file.read(_READ_SIZE):
                size += len(chunk)
                if size > limit_mb * 1024 * 1024:
                    raise HTTPException(status_code=413, detail=f"File is larger than {limit_mb} MB.")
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
    Path(path).unlink(missing_ok=True)
