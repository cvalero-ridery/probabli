"""
sync_connections_redshift.py — Daily Redshift → PostgreSQL connection backfill.

Queries ``driver_connection_times_totals`` in Redshift for the rolling last
72 hours (Caracas time), derives per-hour connected flags from connection
minutes (hour_N > 0), and upserts into ``driver_connections`` with
``source='redshift'``.

Designed to run once per day at 09:00 VET via the scheduler container.

Usage:
    python -m application.sync_connections_redshift
    python -m application.sync_connections_redshift --hours 72
    python -m application.sync_connections_redshift --as-of 2026-06-19T09:00
"""

from __future__ import annotations

import argparse
import datetime as dt
import sys

from domain.services.prediction_engine import _parse_bool_flag
from infrastructure.config.settings import get_settings
from infrastructure.config.timezone import CARACAS_TZ
from infrastructure.database.postgresql_adapter import (
    upsert_driver_connections_redshift_sync,
    upsert_drivers_sync,
)
from infrastructure.database.redshift_adapter import RedshiftAdapter

DEFAULT_LOOKBACK_HOURS = 72


def _caracas_bucket(connection_date: dt.date, hour_of_day: int) -> dt.datetime:
    return dt.datetime.combine(
        connection_date,
        dt.time(hour=hour_of_day),
        tzinfo=CARACAS_TZ,
    )


def rows_to_connection_records(
    daily_rows: list[dict],
    *,
    window_start: dt.datetime,
    window_end: dt.datetime,
) -> list[dict]:
    """Expand Redshift daily rows into driver_connections upsert records."""
    records: list[dict] = []
    for row in daily_rows:
        provider_id = int(row["provider_id"])
        observed_date = dt.date.fromisoformat(str(row["observed_date"])[:10])
        for hour in range(24):
            bucket = _caracas_bucket(observed_date, hour)
            if bucket < window_start or bucket >= window_end:
                continue
            records.append(
                {
                    "provider_id": provider_id,
                    "connection_date": observed_date.isoformat(),
                    "hour_of_day": hour,
                    "connected": _parse_bool_flag(row.get(f"hour_{hour}")),
                }
            )
    return records


def sync_connections_from_redshift(
    *,
    lookback_hours: int = DEFAULT_LOOKBACK_HOURS,
    as_of: dt.datetime | None = None,
) -> dict:
    """Fetch last N hours from Redshift and upsert driver_connections."""
    if lookback_hours <= 0:
        raise ValueError("lookback_hours must be positive")

    window_end = as_of or dt.datetime.now(tz=CARACAS_TZ)
    if window_end.tzinfo is None:
        window_end = window_end.replace(tzinfo=CARACAS_TZ)
    else:
        window_end = window_end.astimezone(CARACAS_TZ)

    window_start = window_end - dt.timedelta(hours=lookback_hours)
    start_date = window_start.date()
    end_date = window_end.date()

    print(
        f"[connections-redshift] window={window_start.isoformat()} → {window_end.isoformat()} "
        f"({lookback_hours}h)  dates={start_date}..{end_date}"
    )

    settings = get_settings()
    repo = RedshiftAdapter(settings)
    daily_rows = repo.fetch_daily_rows(start_date, end_date)
    print(f"  Redshift rows: {len(daily_rows):,}")

    records = rows_to_connection_records(
        daily_rows,
        window_start=window_start,
        window_end=window_end,
    )
    connected_n = sum(1 for r in records if r["connected"])
    print(
        f"  Hourly records in window: {len(records):,} "
        f"({connected_n:,} connected, {len(records) - connected_n:,} disconnected)"
    )

    provider_ids = sorted({r["provider_id"] for r in records})
    if provider_ids:
        upsert_drivers_sync({}, provider_ids, window_end.date())
        print(f"  dim_drivers ensured for {len(provider_ids):,} providers")

    upserted = upsert_driver_connections_redshift_sync(records)
    summary = {
        "window_start": window_start.isoformat(),
        "window_end": window_end.isoformat(),
        "lookback_hours": lookback_hours,
        "redshift_rows": len(daily_rows),
        "records_in_window": len(records),
        "connected_hours": connected_n,
        "upserted": upserted,
        "status": "ok",
    }
    print(f"[connections-redshift] done  upserted={upserted:,}")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Sync driver hourly connections from Redshift (last 72h by default)"
    )
    parser.add_argument(
        "--hours",
        type=int,
        default=DEFAULT_LOOKBACK_HOURS,
        help=f"Rolling lookback window in hours (default {DEFAULT_LOOKBACK_HOURS})",
    )
    parser.add_argument(
        "--as-of",
        default=None,
        help="Reference end of window in Caracas time (YYYY-MM-DD or YYYY-MM-DDTHH:MM)",
    )
    args = parser.parse_args()

    as_of: dt.datetime | None = None
    if args.as_of:
        raw = args.as_of.strip()
        if "T" in raw:
            as_of = dt.datetime.fromisoformat(raw)
        else:
            as_of = dt.datetime.fromisoformat(raw + "T09:00")
        if as_of.tzinfo is None:
            as_of = as_of.replace(tzinfo=CARACAS_TZ)

    try:
        sync_connections_from_redshift(lookback_hours=args.hours, as_of=as_of)
    except Exception as exc:
        print(f"[connections-redshift] FATAL: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
