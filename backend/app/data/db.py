"""Postgres connection pool (psycopg 3, async).

One pool is shared by the repositories and the LangGraph checkpointer. The
checkpointer requires autocommit, dict rows and no prepared statements, so the
pool is configured that way; code that needs a transaction opens one
explicitly with ``conn.transaction()``.
"""

from __future__ import annotations

from pathlib import Path

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from app.core.config import get_settings

SCHEMA_PATH = Path(__file__).with_name("schema.sql")

_pool: AsyncConnectionPool | None = None


async def open_pool(min_size: int = 1, max_size: int = 10) -> AsyncConnectionPool:
    global _pool
    if _pool is None:
        pool = AsyncConnectionPool(
            conninfo=get_settings().database_url,
            min_size=min_size,
            max_size=max_size,
            open=False,
            kwargs={"autocommit": True, "row_factory": dict_row, "prepare_threshold": 0},
            # Validate each connection on checkout, so a database restart does not hand
            # out dead connections (which would surface as 500s until they are discarded).
            check=AsyncConnectionPool.check_connection,
        )
        try:
            await pool.open(wait=True, timeout=30)
        except Exception:
            await pool.close()
            raise
        _pool = pool
    return _pool


def get_pool() -> AsyncConnectionPool:
    if _pool is None:
        raise RuntimeError("Database pool is not open. Call open_pool() at startup.")
    return _pool


async def close_pool() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


async def apply_schema() -> None:
    sql = SCHEMA_PATH.read_text(encoding="utf-8")
    async with get_pool().connection() as conn:
        # Serialise concurrent migrators (e.g. several containers starting at once).
        async with conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock(724001)")
            # prepare=False: a multi-statement script must use the simple query protocol.
            await conn.execute(sql, prepare=False)


def to_pgvector(values: list[float]) -> str:
    """Format a vector as a pgvector literal; used with an explicit ::vector cast."""
    return "[" + ",".join(f"{v:.7f}" for v in values) + "]"
