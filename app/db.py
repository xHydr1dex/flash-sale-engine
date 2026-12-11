"""Postgres connection pool and schema setup."""
from pathlib import Path

import asyncpg

from . import config

SCHEMA_FILE = Path(__file__).with_name("schema.sql")
# Arbitrary number. Every worker runs the schema at startup; this lock makes them take turns,
# because concurrent CREATE TABLE IF NOT EXISTS can still fail in Postgres.
SCHEMA_LOCK_ID = 727274


async def create_monitor_pool() -> asyncpg.Pool:
    """A separate, tiny pool for the demo's live dashboard. Under the simple version's rush,
    thousands of bookings queue for the main pool; the dashboard must not wait behind them,
    or it freezes exactly when there's most to see. One connection per worker, opened only
    when used: 8 workers x (10 + 1) = 88, under Postgres' 100."""
    return await asyncpg.create_pool(config.DATABASE_URL, min_size=0, max_size=1)


async def create_pool() -> asyncpg.Pool:
    pool = await asyncpg.create_pool(
        config.DATABASE_URL, min_size=2, max_size=config.PG_POOL_SIZE
    )
    async with pool.acquire() as conn:
        await conn.execute("SELECT pg_advisory_lock($1)", SCHEMA_LOCK_ID)
        try:
            await conn.execute(SCHEMA_FILE.read_text())
        finally:
            await conn.execute("SELECT pg_advisory_unlock($1)", SCHEMA_LOCK_ID)
    return pool
