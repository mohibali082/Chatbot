"""Shared fixtures.

Database tests use a separate database (``<name>_test``) on the same server,
created on demand, so running tests never touches the app's data. They are
skipped when no Postgres server is reachable.
"""

from __future__ import annotations

import os
from urllib.parse import urlparse, urlunparse

import psycopg
import pytest

os.environ.setdefault("TRACING_ENABLED", "false")


def _test_database_url() -> str:
    from app.core.config import get_settings

    explicit = os.environ.get("TEST_DATABASE_URL")
    if explicit:
        return explicit
    parsed = urlparse(get_settings().database_url)
    return urlunparse(parsed._replace(path=f"{parsed.path.rstrip('/')}_test"))


async def _ensure_database(url: str) -> None:
    parsed = urlparse(url)
    admin_url = urlunparse(parsed._replace(path="/postgres"))
    name = parsed.path.lstrip("/")
    async with await psycopg.AsyncConnection.connect(admin_url, autocommit=True, connect_timeout=3) as conn:
        cur = await conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,))
        if await cur.fetchone() is None:
            await conn.execute(f'CREATE DATABASE "{name}"')


@pytest.fixture(scope="session")
async def db():
    """Open the pool on the test database with schema, checkpoint tables and seed data."""
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    from app.core.config import get_settings
    from app.data import db as db_module
    from scripts.seed_ads import seed

    url = _test_database_url()
    try:
        await _ensure_database(url)
    except Exception as exc:
        pytest.skip(f"No Postgres available for DB tests: {exc}")
    settings = get_settings()
    original = settings.database_url
    settings.database_url = url
    pool = await db_module.open_pool()
    await db_module.apply_schema()
    await AsyncPostgresSaver(conn=pool).setup()
    await seed()
    yield pool
    await db_module.close_pool()
    settings.database_url = original


@pytest.fixture
def fake_embedder():
    from app.retrieval.embeddings import set_embedder
    from tests.fakes import HashEmbedder

    embedder = HashEmbedder()
    set_embedder(embedder)
    yield embedder
    set_embedder(None)
