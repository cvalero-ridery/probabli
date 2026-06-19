"""
predictions.py — Per-driver and fleet-level prediction endpoints.

Reads from PostgreSQL (predictions_current table) instead of CSV files.
"""
from __future__ import annotations

import datetime as dt
from collections import defaultdict

from fastapi import APIRouter, Query, HTTPException

from api.schemas.prediction import (
    DriverPrediction,
    ForecastDatesResponse,
    HourPrediction,
    PredictionsResponse,
    SummaryHour,
    SummaryResponse,
)
from infrastructure.database.db_pool import get_pool
from infrastructure.database import postgresql_adapter as db

router = APIRouter(prefix="/api/predictions", tags=["predictions"])


@router.get("", response_model=PredictionsResponse)
async def get_predictions(
    date: str = Query(default=None, description="ISO date (YYYY-MM-DD). Defaults to today."),
    driver_id: int | None = Query(default=None, description="Filter to a specific provider_id."),
    min_probability: float = Query(default=0.0, ge=0.0, le=1.0),
) -> PredictionsResponse:
    """Return per-driver hourly predictions for a given forecast date."""
    target_date = date or dt.date.today().isoformat()
    pool = get_pool()

    rows = await db.get_predictions(pool, target_date, driver_id, min_probability)

    if not rows:
        return PredictionsResponse(
            forecast_date=target_date,
            context_bucket="unknown",
            drivers=[],
        )

    context_bucket = rows[0].get("context_bucket", "normal")

    # Group rows by driver
    driver_hours: dict[int, list[dict]] = defaultdict(list)
    driver_meta: dict[int, dict] = {}
    for row in rows:
        pid = int(row["provider_id"])
        driver_hours[pid].append(row)
        if pid not in driver_meta:
            driver_meta[pid] = row

    # Build shift blocks from the full 24-hour profile per driver
    def compute_shift_block(hours: list[dict]) -> str:
        if not hours:
            return "Undetermined"
        probs = {int(h["hour_of_day"]): float(h["probability_connected"]) for h in hours}
        total_avg = sum(probs.values()) / 24
        if total_avg < 0.02:
            return "Undetermined"
        blocks = {
            "Dawn":      sum(probs.get(h, 0) for h in range(0, 6)) / 6,
            "Morning":   sum(probs.get(h, 0) for h in range(6, 11)) / 5,
            "Midday":    sum(probs.get(h, 0) for h in range(11, 15)) / 4,
            "Afternoon": sum(probs.get(h, 0) for h in range(15, 20)) / 5,
            "Night":     sum(probs.get(h, 0) for h in range(20, 24)) / 4,
        }
        return max(blocks, key=blocks.get)

    drivers: list[DriverPrediction] = []
    for pid, hours_rows in sorted(driver_hours.items()):
        meta = driver_meta[pid]
        hour_list = [
            HourPrediction(
                hour=int(r["hour_of_day"]),
                probability_base=float(r.get("probability_base") or r.get("probability_connected") or 0),
                probability_connected=float(r.get("probability_connected") or 0),
                probability_rain_adjusted=(
                    float(r["probability_rain_adjusted"])
                    if r.get("probability_rain_adjusted") is not None
                    else None
                ),
                probability_live_adjusted=(
                    float(r["probability_live_adjusted"])
                    if r.get("probability_live_adjusted") is not None
                    else None
                ),
            )
            for r in sorted(hours_rows, key=lambda x: int(x["hour_of_day"]))
        ]
        rain_sens = meta.get("rain_sensitivity")
        drivers.append(
            DriverPrediction(
                provider_id=pid,
                mongo_id=str(meta.get("mongo_id") or ""),
                is_ecr=bool(meta.get("is_ecr", True)),
                city=str(meta.get("city") or ""),
                rain_sensitivity=float(rain_sens) if rain_sens is not None else None,
                has_car_assigned=bool(meta.get("has_car_assigned")),
                activity_status=str(meta.get("activity_state") or "active"),
                shift_block=compute_shift_block(hours_rows),
                hours=hour_list,
            )
        )

    return PredictionsResponse(
        forecast_date=target_date,
        context_bucket=context_bucket,
        drivers=drivers,
    )


@router.get("/forecast-dates", response_model=ForecastDatesResponse)
async def get_forecast_dates() -> ForecastDatesResponse:
    """Return the forecast date window from the latest pipeline run."""
    pool = get_pool()
    dates = await db.get_forecast_dates(pool)
    run = await db.get_last_pipeline_run(pool)
    return ForecastDatesResponse(
        forecast_dates=dates,
        window_start=str(run["forecast_window_start"]) if run and run.get("forecast_window_start") else None,
        window_end=str(run["forecast_window_end"]) if run and run.get("forecast_window_end") else None,
    )


@router.get("/summary", response_model=SummaryResponse)
async def get_summary(
    date: str = Query(default=None, description="ISO date (YYYY-MM-DD). Defaults to today."),
) -> SummaryResponse:
    """Return fleet-wide average probabilities per hour for a given forecast date."""
    target_date = date or dt.date.today().isoformat()
    pool = get_pool()

    rows = await db.get_fleet_summary(pool, target_date)

    if not rows:
        return SummaryResponse(
            forecast_date=target_date,
            context_bucket="unknown",
            hours=[],
        )

    context_bucket = rows[0].get("context_bucket", "normal")

    hours = [
        SummaryHour(
            hour=int(r["hour_of_day"]),
            avg_probability=float(r.get("avg_probability") or 0),
            expected_connected_drivers=float(r.get("expected_connected") or 0),
            driver_count=int(r.get("driver_count") or 0),
        )
        for r in sorted(rows, key=lambda x: int(x["hour_of_day"]))
    ]

    return SummaryResponse(
        forecast_date=target_date,
        context_bucket=context_bucket,
        hours=hours,
    )
