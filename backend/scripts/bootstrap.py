"""One-shot startup task (the `migrate` service in docker-compose):

1. apply the schema (idempotent),
2. create the LangGraph checkpoint tables,
3. seed the users and ads.

Usage:  python -m scripts.bootstrap
"""

from __future__ import annotations

import asyncio
import sys

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from app.data.db import apply_schema, close_pool, get_pool, open_pool
from scripts.seed_ads import seed


async def main() -> None:
    for attempt in range(1, 31):
        try:
            await open_pool()
            break
        except Exception as exc:  # database still starting
            print(f"Waiting for the database ({attempt}/30): {exc}", file=sys.stderr)
            await asyncio.sleep(2)
    else:
        raise SystemExit("Database is not reachable.")
    try:
        await apply_schema()
        print("Schema applied.")
        await AsyncPostgresSaver(conn=get_pool()).setup()
        print("Checkpoint tables ready.")
        print("Seeded ads:", await seed())
    finally:
        await close_pool()


if __name__ == "__main__":
    asyncio.run(main())
