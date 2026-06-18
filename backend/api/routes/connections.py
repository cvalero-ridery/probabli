"""
connections.py — Live driver tracking API routes.

Endpoints:
    POST /api/connections/event        — Record a connection event (legacy)
    GET  /api/connections/live         — Current driver locations from driver_location_current
    GET  /api/connections/history      — Historical connection data (legacy)
    GET  /api/connections/driver/{id}/state-history — State changes for one driver
"""
from __future__ import annotations

import datetime as dt
from datetime import timezone

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from infrastructure.database.db_pool import get_pool
from infrastructure.database import postgresql_adapter as db
from infrastructure.config.timezone import CARACAS_TZ
from domain.services.connection_history import (
    dedupe_connection_history_rows,
    enrich_connection_history,
)
from api.schemas.prediction import (
    DriverStateHistoryResponse,
    HourlyConnectionActualsResponse,
    HourlyActualHour,
    LiveDriverLocation,
    LiveDriversResponse,
    StateChangeItem,
)

router = APIRouter(prefix="/api/connections", tags=["connections"])


class ConnectionEvent(BaseModel):
    provider_id: int
    connected: bool
    hour_of_day: int | None = None          # if None, uses current hour
    connection_date: str | None = None      # if None, uses today
    source: str = "realtime_push"


@router.get("/live", response_model=LiveDriversResponse)
async def get_live_drivers() -> LiveDriversResponse:
    """
    Returns all currently active+approved drivers with their latest position.

    Data comes from driver_location_current (UPSERT every 30s by the tracker).
    If the table is empty (tracker not running), returns an empty response.
    is_stale=True means the driver's last event was > 5 min ago.
    """
    pool = get_pool()
    rows = await db.get_live_drivers(pool)

    drivers = [
        LiveDriverLocation(
            provider_id=r["provider_id"],
            mongo_id=r.get("mongo_id"),
            lat=r.get("lat"),
            lng=r.get("lng"),
            is_active=r.get("is_active"),
            is_approved=r.get("is_approved"),
            is_available=r.get("is_available"),
            is_trip=r.get("is_trip"),
            location_updated_time=r.get("location_updated_time"),
            last_event_at=r.get("last_event_at"),
            is_stale=r.get("is_stale"),
        )
        for r in rows
    ]

    active_count = sum(1 for d in drivers if d.is_active == 1)
    approved_count = sum(1 for d in drivers if d.is_approved == 1)
    available_count = sum(1 for d in drivers if d.is_available == 1)
    stale_count = sum(1 for d in drivers if d.is_stale)

    return LiveDriversResponse(
        timestamp=dt.datetime.now(tz=timezone.utc),
        active_count=active_count,
        approved_count=approved_count,
        available_count=available_count,
        stale_count=stale_count,
        drivers=drivers,
    )


@router.get("/driver/{provider_id}/state-history", response_model=DriverStateHistoryResponse)
async def get_driver_state_history(
    provider_id: int,
    limit: int = Query(default=100, ge=1, le=1000),
) -> DriverStateHistoryResponse:
    """
    Returns the state change history for a specific driver.

    Each row represents one change to is_active, is_approved, or is_available,
    written immediately by the tracker when detected in the Change Stream.
    """
    pool = get_pool()
    rows = await db.get_driver_state_history(pool, provider_id, limit)

    if not rows:
        # Return empty response — driver may exist but have no state changes yet
        return DriverStateHistoryResponse(
            provider_id=provider_id,
            total_changes=0,
            changes=[],
        )

    changes = [
        StateChangeItem(
            id=r["id"],
            changed_at=r["changed_at"],
            cluster_time=r.get("cluster_time"),
            field_name=r["field_name"],
            new_value=r.get("new_value"),
            operation_type=r.get("operation_type"),
        )
        for r in rows
    ]

    return DriverStateHistoryResponse(
        provider_id=provider_id,
        total_changes=len(changes),
        changes=changes,
    )


@router.post("/event", status_code=201)
async def record_connection_event(event: ConnectionEvent) -> dict:
    """Record a real-time driver connection or disconnection event.

    Used by webhooks from the mobile app when a driver connects or disconnects.
    Data is stored in driver_connections table for calibration and impact analysis.
    """
    pool = get_pool()
    connection_date = event.connection_date or dt.date.today().isoformat()
    hour = event.hour_of_day if event.hour_of_day is not None else dt.datetime.now().hour

    if not (0 <= hour <= 23):
        raise HTTPException(status_code=400, detail="hour_of_day must be between 0 and 23")

    await db.record_connection_event(
        pool=pool,
        provider_id=event.provider_id,
        connection_date=connection_date,
        hour_of_day=hour,
        connected=event.connected,
        source=event.source,
    )

    return {
        "recorded": True,
        "provider_id": event.provider_id,
        "connection_date": connection_date,
        "hour_of_day": hour,
        "connected": event.connected,
        "source": event.source,
    }


@router.get("/history")
async def get_connection_history(
    driver_id: int = Query(..., description="provider_id to query"),
    date_from: str = Query(default=None, description="Start date (ISO). Defaults to 14 days ago."),
    date_to: str = Query(default=None, description="End date (ISO). Defaults to today."),
) -> list[dict]:
    """Return historical connection actuals for a driver (Caracas local hours)."""
    pool = get_pool()
    now_caracas = dt.datetime.now(tz=CARACAS_TZ)
    today_caracas = now_caracas.date()
    date_to_val = dt.date.fromisoformat(date_to) if date_to else today_caracas
    date_from_val = (
        dt.date.fromisoformat(date_from)
        if date_from
        else today_caracas - dt.timedelta(days=14)
    )
    rows = await db.get_connection_history(pool, driver_id, date_from_val, date_to_val)

    live_connected: bool | None = None
    if date_from_val <= today_caracas <= date_to_val:
        live_connected = await db.get_driver_live_connected(pool, driver_id)

    enriched: list[dict] = []
    day = date_from_val
    while day <= date_to_val:
        enriched.extend(
            enrich_connection_history(
                rows,
                provider_id=driver_id,
                target_date=day,
                is_today=(day == today_caracas),
                current_hour=now_caracas.hour,
                live_connected=live_connected if day == today_caracas else None,
            )
        )
        day += dt.timedelta(days=1)

    return dedupe_connection_history_rows(enriched)


@router.get("/hourly-actuals", response_model=HourlyConnectionActualsResponse)
async def get_hourly_connection_actuals(
    date: str = Query(..., description="Date (ISO, Caracas calendar day)"),
) -> HourlyConnectionActualsResponse:
    """Hourly fleet connection actuals from tracker (driver_connections + live merge for current hour)."""
    pool = get_pool()
    target_date = dt.date.fromisoformat(date)
    rows = await db.get_hourly_connection_actuals(pool, target_date)
    hours = [
        HourlyActualHour(
            hour=int(r["hour"]),
            connected_count=int(r["connected_count"]),
            provider_ids=[int(pid) for pid in r["provider_ids"]],
            was_connected_provider_ids=[
                int(pid) for pid in r["was_connected_provider_ids"]
            ],
        )
        for r in rows
    ]
    return HourlyConnectionActualsResponse(date=date, hours=hours)
