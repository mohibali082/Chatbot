"""Running one ingestion job: shared by the background worker and ``POST /api/jobs/run``.

* Transient failures (rate limits, network) are retried with exponential backoff.
* ``IngestionError`` (unsupported/corrupt/empty file) fails at once: retrying won't help.
* A heartbeat keeps the job's lock fresh, so a long job is never reclaimed while it runs.
"""

from __future__ import annotations

import asyncio
import logging

from app.core.config import get_settings
from app.core.errors import ConfigError, DocumentDeletedError, IngestionError, describe_llm_error
from app.data import docs_repo
from app.ingestion.pipeline import ingest_document

log = logging.getLogger("jobs")


async def heartbeat(job_id: int, interval_s: float) -> None:
    """Keep the job's lock fresh while it runs, so a long job (e.g. a video) is never
    mistaken for a crashed one and processed twice by another worker."""
    while True:
        await asyncio.sleep(interval_s)
        try:
            await docs_repo.touch_job(job_id)
        except Exception:
            log.exception("Job %s: heartbeat failed", job_id)


async def process_one(job: dict) -> None:
    job_id, doc_id = job["id"], str(job["document_id"])
    attempt, max_attempts = job["attempts"], job["max_attempts"]
    log.info("Job %s: ingesting document %s (attempt %s/%s)", job_id, doc_id, attempt, max_attempts)
    beat = asyncio.create_task(heartbeat(job_id, max(1.0, get_settings().job_lock_timeout_s / 3)))
    try:
        await docs_repo.update_document_progress(doc_id, status="processing", stage="starting", progress=1)
        await ingest_document(doc_id)
        await docs_repo.complete_job(job_id)
        log.info("Job %s: done", job_id)
    except DocumentDeletedError as exc:  # a normal outcome, not an error: stop and discard the work
        log.info("Job %s: %s", job_id, exc)
        await docs_repo.complete_job(job_id)
    except (IngestionError, ConfigError) as exc:
        log.warning("Job %s: permanent failure: %s", job_id, exc)
        await docs_repo.fail_job(job_id, str(exc), retry_in_s=None)
        await docs_repo.update_document_progress(doc_id, status="failed", stage="failed", progress=100, error=str(exc))
    except Exception as exc:
        log.exception("Job %s: failed", job_id)
        message = describe_llm_error(exc)
        if attempt < max_attempts:
            delay = min(300, 15 * 2 ** (attempt - 1))
            await docs_repo.fail_job(job_id, f"{type(exc).__name__}: {exc}", retry_in_s=delay)
            await docs_repo.update_document_progress(
                doc_id, status="queued", stage=f"retrying in {delay}s (attempt {attempt}/{max_attempts}): {message}",
                progress=0,
            )
        else:
            await docs_repo.fail_job(job_id, f"{type(exc).__name__}: {exc}", retry_in_s=None)
            await docs_repo.update_document_progress(doc_id, status="failed", stage="failed", progress=100,
                                                     error=message)
    finally:
        beat.cancel()
