"""Background ingestion worker.

Polls the Postgres ``jobs`` table, claims jobs with ``FOR UPDATE SKIP LOCKED``
(so several workers can run safely) and runs the ingestion pipeline.

* Transient failures (rate limits, network) are retried with exponential backoff.
* ``IngestionError`` (unsupported/corrupt/empty file) fails at once: retrying won't help.
* A job left 'running' by a crashed worker is reclaimed after JOB_LOCK_TIMEOUT_S.

Run with:  python -m worker.main
"""

from __future__ import annotations

import asyncio
import logging
import signal

from app.core.config import get_settings
from app.core.errors import ConfigError, DocumentDeletedError, IngestionError, describe_llm_error
from app.data import docs_repo
from app.data.db import close_pool, open_pool
from app.ingestion.pipeline import ingest_document
from app.observability.tracing import setup_tracing, shutdown_tracing

log = logging.getLogger("worker")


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


async def worker_loop(slot: int, stop: asyncio.Event) -> None:
    settings = get_settings()
    while not stop.is_set():
        try:
            job = await docs_repo.claim_job(settings.job_lock_timeout_s)
        except Exception:
            log.exception("Slot %s: could not claim a job; retrying", slot)
            job = None
        if job is None:
            try:
                await asyncio.wait_for(stop.wait(), timeout=settings.worker_poll_seconds)
            except TimeoutError:
                pass
            continue
        await process_one(job)


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = get_settings()
    setup_tracing("worker")
    await open_pool(min_size=1, max_size=settings.worker_concurrency + 2)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:  # Windows
            pass
    log.info("Worker started with %s slot(s)", settings.worker_concurrency)
    try:
        await asyncio.gather(*(worker_loop(i, stop) for i in range(settings.worker_concurrency)))
    finally:
        await close_pool()
        shutdown_tracing()
        log.info("Worker stopped")


if __name__ == "__main__":
    asyncio.run(main())
