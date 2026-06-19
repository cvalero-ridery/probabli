"""
db_pool.py — asyncpg connection pool for FastAPI.

The pool is created once at application startup (via FastAPI lifespan)
and closed gracefully at shutdown.

Usage in FastAPI:
    from infrastructure.database.db_pool import get_pool

    @app.get("/example")
    async def example(pool=Depends(get_pool)):
        async with pool.acquire() as conn:
            rows = await conn.fetch("SELECT ...")
"""
from __future__ import annotations

import json

import asyncpg
from infrastructure.config.settings import get_settings

_pool: asyncpg.Pool | None = None


async def _init_connection(conn: asyncpg.Connection) -> None:
    """Decode JSON/JSONB columns into Python objects instead of raw strings."""
    for typename in ("json", "jsonb"):
        await conn.set_type_codec(
            typename,
            encoder=json.dumps,
            decoder=json.loads,
            schema="pg_catalog",
        )


async def create_pool() -> asyncpg.Pool:
    """Create the asyncpg connection pool. Called once at startup."""
    global _pool
    settings = get_settings()

    # asyncpg expects postgresql:// not postgresql+asyncpg://
    dsn = settings.database_url.replace("postgresql+asyncpg://", "postgresql://")

    _pool = await asyncpg.create_pool(
        dsn=dsn,
        min_size=5,
        max_size=20,
        command_timeout=60,
        max_inactive_connection_lifetime=300,
        init=_init_connection,
    )

    async with _pool.acquire() as conn:
        await conn.execute("""
            ALTER TABLE dim_drivers
            ADD COLUMN IF NOT EXISTS is_ecr BOOLEAN NOT NULL DEFAULT TRUE
        """)

    return _pool


async def close_pool() -> None:
    """Close the connection pool. Called at shutdown."""
    global _pool
    if _pool:
        await _pool.close()
        _pool = None


def get_pool() -> asyncpg.Pool:
    """Return the active pool. Raises RuntimeError if not initialized."""
    if _pool is None:
        raise RuntimeError("Database pool not initialized. Call create_pool() first.")
    return _pool
