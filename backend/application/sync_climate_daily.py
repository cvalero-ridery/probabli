"""
sync_climate_daily.py — Daily climate sync for Caracas H3 hexagons.

Fetches hourly rain / precipitation / probability for the previous Caracas
calendar day from Open-Meteo and upserts into climate_historical.

Designed to run once per day via the climate-sync Docker cron service.

Usage:
    python -m application.sync_climate_daily
    python -m application.sync_climate_daily --date 2026-06-17
    python -m application.sync_climate_daily --backfill-days 7
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import sys

from infrastructure.config.timezone import CARACAS_TZ
from infrastructure.climate.open_meteo_client import OpenMeteoClient, DEFAULT_BASE_URL
from infrastructure.climate.climate_repository import (
    load_hexagons,
    upsert_observations,
    coverage_for_date,
)


def sync_climate_for_date(
    target_date: dt.date,
    *,
    base_url: str | None = None,
    request_delay: float = 0.2,
) -> dict:
    """Fetch and store 24 hourly rows per hexagon for target_date (Caracas day)."""
    hexagons = load_hexagons()
    if not hexagons:
        raise RuntimeError("dim_climate_hexagons is empty — run climate import first")

    client = OpenMeteoClient(
        base_url=base_url or os.environ.get("OPEN_METEO_BASE_URL", DEFAULT_BASE_URL),
        request_delay_seconds=request_delay,
    )

    all_records: list[dict] = []
    errors: list[str] = []

    print(f"[climate-sync] target_date={target_date}  hexagons={len(hexagons)}")

    for idx, hex_row in enumerate(hexagons, start=1):
        h3 = hex_row["h3_index"]
        lat = float(hex_row["latitude_api"])
        lng = float(hex_row["longitude_api"])
        try:
            hours = client.fetch_hourly_for_date(lat, lng, target_date)
            for hour in hours:
                all_records.append({"h3_index": h3, **hour})
            print(f"  [{idx:2d}/{len(hexagons)}] {h3}  ok  ({len(hours)} h)")
        except Exception as exc:
            msg = f"{h3}: {exc}"
            errors.append(msg)
            print(f"  [{idx:2d}/{len(hexagons)}] {h3}  FAIL  {exc}")

    upserted = upsert_observations(all_records)
    coverage = coverage_for_date(target_date)

    summary = {
        "target_date": target_date.isoformat(),
        "hexagons_total": len(hexagons),
        "hexagons_ok": len(hexagons) - len(errors),
        "hexagons_failed": len(errors),
        "rows_upserted": upserted,
        "coverage": coverage,
        "errors": errors,
        "status": "ok" if not errors and coverage["complete"] else "partial",
    }

    print(
        f"[climate-sync] done  upserted={upserted:,}  "
        f"coverage={coverage['rows_found']:,}/{coverage['rows_expected']:,}  "
        f"status={summary['status']}"
    )
    if coverage["hexagons_missing"]:
        print(f"  hexagons without data: {coverage['hexagons_missing']}")
    if coverage["hexagons_with_gaps"]:
        print(f"  hexagons with <24 h: {len(coverage['hexagons_with_gaps'])}")

    return summary


def _default_yesterday() -> dt.date:
    return (dt.datetime.now(tz=CARACAS_TZ).date() - dt.timedelta(days=1))


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Sync yesterday's hourly rain data for all Caracas H3 hexagons"
    )
    parser.add_argument(
        "--date",
        default=None,
        help="Caracas calendar date to sync (YYYY-MM-DD). Default: yesterday.",
    )
    parser.add_argument(
        "--backfill-days",
        type=int,
        default=0,
        help="Also sync N days before --date (or yesterday). 0 = single day only.",
    )
    parser.add_argument(
        "--request-delay",
        type=float,
        default=float(os.environ.get("CLIMATE_SYNC_REQUEST_DELAY_SECONDS", "0.2")),
        help="Seconds between Open-Meteo requests (default 0.2).",
    )
    args = parser.parse_args()

    if args.date:
        end_date = dt.date.fromisoformat(args.date)
    else:
        end_date = _default_yesterday()

    dates: list[dt.date] = []
    for offset in range(args.backfill_days, -1, -1):
        dates.append(end_date - dt.timedelta(days=offset))

    failed = False
    for target in dates:
        try:
            result = sync_climate_for_date(
                target,
                request_delay=args.request_delay,
            )
            if result["status"] != "ok":
                failed = True
        except Exception as exc:
            print(f"[climate-sync] FATAL for {target}: {exc}", file=sys.stderr)
            failed = True

    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
