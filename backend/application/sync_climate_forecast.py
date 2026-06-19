"""
sync_climate_forecast.py — Hourly 7-day rain forecast sync for Caracas H3 hexagons.

Fetches forward-looking hourly data from Open-Meteo /v1/forecast and upserts
into climate_forecast, then recomputes probability_rain_adjusted.

Usage:
    python -m application.sync_climate_forecast
    python -m application.sync_climate_forecast --forecast-days 7
"""

from __future__ import annotations

import argparse
import os
import sys

from infrastructure.climate.open_meteo_client import OpenMeteoClient, FORECAST_BASE_URL
from infrastructure.climate.climate_repository import (
    load_hexagons,
    upsert_forecast,
    prune_stale_forecast,
    latest_forecast_fetched_at,
)
from infrastructure.config.pipeline_params import DEFAULT_PARAMS
from infrastructure.database.postgresql_adapter import recompute_rain_adjusted_sync


def _rain_effect_params() -> tuple[float, float]:
    """Load rain intensity ramp thresholds from env or pipeline defaults."""
    min_mm = float(os.environ.get("RAIN_EFFECT_MIN_MM", str(DEFAULT_PARAMS.rain_effect_min_mm)))
    full_mm = float(os.environ.get("RAIN_EFFECT_FULL_MM", str(DEFAULT_PARAMS.rain_effect_full_mm)))
    return min_mm, full_mm


def sync_climate_forecast(
    forecast_days: int = 7,
    request_delay: float = 0.2,
    skip_recompute: bool = False,
) -> dict:
    """Fetch 7-day forecast for all hexagons and recompute rain-adjusted predictions."""
    hexagons = load_hexagons()
    if not hexagons:
        raise RuntimeError("dim_climate_hexagons is empty — run climate import first")

    client = OpenMeteoClient(
        base_url=os.environ.get("OPEN_METEO_FORECAST_URL", FORECAST_BASE_URL),
        request_delay_seconds=request_delay,
    )

    all_records: list[dict] = []
    errors: list[str] = []

    print(f"[climate-forecast] hexagons={len(hexagons)}  days={forecast_days}")

    for idx, hex_row in enumerate(hexagons, start=1):
        h3 = hex_row["h3_index"]
        lat = float(hex_row["latitude_api"])
        lng = float(hex_row["longitude_api"])
        try:
            hours = client.fetch_forecast(lat, lng, forecast_days=forecast_days)
            for hour in hours:
                all_records.append({"h3_index": h3, **hour})
            print(f"  [{idx:2d}/{len(hexagons)}] {h3}  ok  ({len(hours)} future h)")
        except Exception as exc:
            msg = f"{h3}: {exc}"
            errors.append(msg)
            print(f"  [{idx:2d}/{len(hexagons)}] {h3}  FAIL  {exc}")

    upserted = upsert_forecast(all_records)
    pruned = prune_stale_forecast()

    adjusted = 0
    if not skip_recompute:
        min_mm, full_mm = _rain_effect_params()
        adjusted = recompute_rain_adjusted_sync(min_mm=min_mm, full_mm=full_mm)

    fetched_at = latest_forecast_fetched_at()

    summary = {
        "hexagons_total": len(hexagons),
        "hexagons_ok": len(hexagons) - len(errors),
        "hexagons_failed": len(errors),
        "rows_upserted": upserted,
        "rows_pruned": pruned,
        "predictions_adjusted": adjusted,
        "fetched_at": fetched_at.isoformat() if fetched_at else None,
        "errors": errors,
        "status": "ok" if not errors else "partial",
    }

    print(
        f"[climate-forecast] done  upserted={upserted:,}  pruned={pruned:,}  "
        f"adjusted={adjusted:,}  status={summary['status']}"
    )
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Sync 7-day rain forecast for all Caracas H3 hexagons"
    )
    parser.add_argument(
        "--forecast-days",
        type=int,
        default=int(os.environ.get("CLIMATE_FORECAST_DAYS", "7")),
        help="Number of forecast days (default 7).",
    )
    parser.add_argument(
        "--request-delay",
        type=float,
        default=float(os.environ.get("CLIMATE_SYNC_REQUEST_DELAY_SECONDS", "0.2")),
        help="Seconds between Open-Meteo requests.",
    )
    parser.add_argument(
        "--skip-recompute",
        action="store_true",
        help="Only fetch forecast; do not recompute probability_rain_adjusted.",
    )
    args = parser.parse_args()

    try:
        result = sync_climate_forecast(
            forecast_days=args.forecast_days,
            request_delay=args.request_delay,
            skip_recompute=args.skip_recompute,
        )
        if result["status"] != "ok":
            sys.exit(1)
    except Exception as exc:
        print(f"[climate-forecast] FATAL: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
