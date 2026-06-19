"""
drivers.py — Driver list endpoint.

Reads from PostgreSQL (predictions_current + dim_drivers) instead of CSV files.
"""
from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Query

from api.schemas.prediction import DriverListItem
from infrastructure.database.db_pool import get_pool
from infrastructure.database import postgresql_adapter as db

router = APIRouter(prefix="/api/drivers", tags=["drivers"])


@router.get("", response_model=list[DriverListItem])
async def list_drivers(
    date: str = Query(default=None, description="ISO date (YYYY-MM-DD). Defaults to today."),
) -> list[DriverListItem]:
    """Return all drivers with their activity status for the given forecast date."""
    target_date = date or dt.date.today().isoformat()
    pool = get_pool()

    rows = await db.get_drivers(pool, target_date)

    items = []
    for r in rows:
        rain_sens = r.get("rain_sensitivity")
        items.append(
            DriverListItem(
                provider_id=int(r["provider_id"]),
                mongo_id=str(r.get("mongo_id") or ""),
                city=str(r.get("city") or ""),
                rain_sensitivity=float(rain_sens) if rain_sens is not None else None,
                has_car_assigned=bool(r.get("has_car_assigned")),
                activity_status=str(r.get("activity_state") or "active"),
                shift_block=str(r.get("shift_block") or "Undetermined"),
            )
        )
    return items


@router.get("/cities", response_model=list[str])
async def list_cities() -> list[str]:
    """Return distinct city names known for drivers."""
    pool = get_pool()
    return await db.get_distinct_cities(pool)
