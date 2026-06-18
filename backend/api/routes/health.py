"""
health.py — Service health check endpoint.

Returns service status and last pipeline run timestamp from PostgreSQL.
"""
from __future__ import annotations

import datetime as dt

from fastapi import APIRouter

from infrastructure.database.db_pool import get_pool
from infrastructure.database import postgresql_adapter as db

router = APIRouter(tags=["health"])


@router.get("/health")
async def health() -> dict:
    """Check service health and database connectivity."""
    pool = get_pool()

    db_ok = False
    last_run = None
    driver_count = None

    try:
        run = await db.get_last_pipeline_run(pool)
        db_ok = True
        if run:
            last_run = str(run.get("run_timestamp", ""))[:19]
            driver_count = run.get("driver_count")
    except Exception as exc:
        last_run = f"DB error: {exc}"

    return {
        "status": "ok" if db_ok else "degraded",
        "database": "postgresql",
        "db_connected": db_ok,
        "last_pipeline_run": last_run,
        "driver_count": driver_count,
        "timestamp": dt.datetime.now().isoformat()[:19],
    }
