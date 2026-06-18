"""
climate.py — Rain forecast endpoints backed by climate_forecast table.
"""

from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Query, HTTPException

from api.schemas.climate import (
    ClimateForecastDatesResponse,
    ClimateForecastHour,
    ClimateForecastSummaryResponse,
    ClimateHexagonCell,
    ClimateHexagonsResponse,
)
from infrastructure.database.db_pool import get_pool
from infrastructure.database import postgresql_adapter as db

router = APIRouter(prefix="/api/climate", tags=["climate"])


@router.get("/forecast/summary", response_model=ClimateForecastSummaryResponse)
async def get_forecast_summary(
    date: str = Query(..., description="Caracas local date (YYYY-MM-DD)."),
) -> ClimateForecastSummaryResponse:
    """Return citywide per-hour rain probability for a forecast date."""
    pool = get_pool()
    rows = await db.get_climate_forecast_summary(pool, date)
    hours = [
        ClimateForecastHour(
            hour=int(r["hour"]),
            avg_rain_probability=float(r["avg_rain_probability"])
            if r.get("avg_rain_probability") is not None else None,
            max_rain_probability=float(r["max_rain_probability"])
            if r.get("max_rain_probability") is not None else None,
            avg_rain_mm=float(r["avg_rain_mm"])
            if r.get("avg_rain_mm") is not None else None,
        )
        for r in rows
    ]
    return ClimateForecastSummaryResponse(date=date, hours=hours)


@router.get("/forecast/hexagons", response_model=ClimateHexagonsResponse)
async def get_forecast_hexagons(
    date: str = Query(..., description="Caracas local date (YYYY-MM-DD)."),
    hour: int = Query(..., ge=0, le=23, description="Caracas local hour (0-23)."),
) -> ClimateHexagonsResponse:
    """Return per-hexagon rain data for one Caracas hour (rain map)."""
    pool = get_pool()
    rows = await db.get_climate_forecast_hexagons(pool, date, hour)
    cells = [
        ClimateHexagonCell(
            h3_index=str(r["h3_index"]),
            lat=float(r["lat"]),
            lng=float(r["lng"]),
            rain_probability=float(r["rain_probability"])
            if r.get("rain_probability") is not None else None,
            rain_mm=float(r["rain_mm"])
            if r.get("rain_mm") is not None else None,
        )
        for r in rows
    ]
    return ClimateHexagonsResponse(date=date, hour=hour, cells=cells)


@router.get("/forecast/dates", response_model=ClimateForecastDatesResponse)
async def get_forecast_dates() -> ClimateForecastDatesResponse:
    """Return distinct future Caracas dates in climate_forecast."""
    pool = get_pool()
    dates = await db.get_climate_forecast_dates(pool)
    if not dates:
        today = dt.date.today().isoformat()
        return ClimateForecastDatesResponse(dates=[today])
    return ClimateForecastDatesResponse(dates=dates)
