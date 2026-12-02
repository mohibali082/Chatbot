"""Background ingestion worker.

Polls the Postgres ``jobs`` table, claims jobs with ``FOR UPDATE SKIP LOCKED``
(so several workers can run safely) and runs the ingestion pipeline.

* What one job does (retries, backoff, heartbeat) lives in app/ingestion/jobs.py, shared with
  POST /api/jobs/run (used on serverless hosts that have no worker).
* A job left 'running' by a crashed worker is reclaimed after JOB_LOCK_TIMEOUT_S.

Run with:  python -m worker.main
"""

from __future__ import annotations

import asyncio
import logging
import signal

from app.core.config import get_settings
from app.data import docs_repo
from app.data.db import close_pool, open_pool
from app.ingestion.jobs import process_one
from app.observability.tracing import setup_tracing, shutdown_tracing

log = logging.getLogger("worker")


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
