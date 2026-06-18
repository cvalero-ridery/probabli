"""
sync_postgres.py — Sync driver mongo_ids and/or predictions to PostgreSQL.

Used by the pipeline after export and as a standalone backfill when dim_drivers
was populated without mongo_id (e.g. from CSV migration).

Usage:
    python -m application.sync_postgres --mongo-ids-only
    python -m application.sync_postgres --from-latest-csv
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import glob
import os
import sys
from pathlib import Path


def _load_redshift_mongo_ids(
    today: dt.date | None = None,
    *,
    allow_hist_query: bool = False,
) -> tuple[dict[int, str], list[int]]:
    """Load mongo_ids from Redshift cache + recent window.

    By default skips the slow full-year historical query when the pickle cache
    is missing. Pass allow_hist_query=True to query Redshift for historical data.
    """
    from infrastructure.config.pipeline_params import DEFAULT_PARAMS
    from infrastructure.config.settings import get_settings
    from infrastructure.cache.pickle_cache import PickleCache
    from infrastructure.database.redshift_adapter import RedshiftAdapter
    from infrastructure.database.postgresql_adapter import fetch_dim_driver_ids_sync
    from domain.services.prediction_engine import extract_mongo_ids

    params = DEFAULT_PARAMS
    if today is None:
        today = dt.date.today()

    hist_start = dt.date(today.year, 1, 1)
    hist_end = today - dt.timedelta(days=params.recency_window_days)
    recent_start = today - dt.timedelta(days=params.recency_window_days)
    recent_end = today - dt.timedelta(days=1)

    if hist_end < hist_start:
        hist_start = recent_start
        hist_end = recent_end

    settings = get_settings()
    cache = PickleCache(settings.cache_dir)
    repo = RedshiftAdapter(settings)

    hist_rows = cache.load(hist_end)
    if hist_rows is None:
        if allow_hist_query:
            print(f"  Cache miss for hist_end={hist_end} — querying Redshift historical...")
            hist_rows = repo.fetch_daily_rows(hist_start, hist_end)
            cache.save(hist_end, hist_rows)
        else:
            print(f"  Cache miss for hist_end={hist_end} — skipping historical query (use --full-hist to include)")
            hist_rows = []

    print(f"  Fetching recent rows ({recent_start} → {recent_end})...")
    recent_rows = repo.fetch_daily_rows(recent_start, recent_end)

    mongo_ids = extract_mongo_ids(hist_rows, recent_rows)
    row_provider_ids = sorted(
        {int(r["provider_id"]) for r in hist_rows}
        | {int(r["provider_id"]) for r in recent_rows}
    )

    # Prefer all drivers already in PostgreSQL so we only fill mongo_id gaps
    try:
        provider_ids = fetch_dim_driver_ids_sync()
        if not provider_ids:
            provider_ids = row_provider_ids
    except Exception:
        provider_ids = row_provider_ids

    return mongo_ids, provider_ids


def sync_mongo_ids(today: dt.date | None = None, *, allow_hist_query: bool = False) -> int:
    """Backfill dim_drivers.mongo_id from Redshift via cache + recent extract."""
    from infrastructure.config.settings import get_settings
    from infrastructure.database.postgresql_adapter import upsert_drivers_sync

    if today is None:
        today = dt.date.today()

    print(f"[sync_postgres] Loading mongo_ids (today={today})...")
    mongo_ids, provider_ids = _load_redshift_mongo_ids(today, allow_hist_query=allow_hist_query)
    with_mongo = sum(1 for mid in mongo_ids.values() if mid)

    print(f"  Extracted {with_mongo} mongo_ids for {len(provider_ids)} drivers")
    upsert_drivers_sync(mongo_ids, provider_ids, today)
    print(f"  [OK] dim_drivers upserted ({with_mongo} with mongo_id)")
    return with_mongo


def sync_pipeline_outputs(
    raw_rows: list[dict],
    mongo_ids: dict[int, str],
    provider_ids: list[int],
    today: dt.date,
    run_meta: dict,
    is_ecr_flags: dict[int, bool] | None = None,
    cities: dict[int, str] | None = None,
    rain_sensitivities: dict[int, dict] | None = None,
) -> None:
    """Write dim_drivers, predictions, and run metadata after a pipeline run."""
    from infrastructure.database.postgresql_adapter import (
        upsert_drivers_sync,
        upsert_predictions_sync,
        save_pipeline_run_sync,
        upsert_rain_sensitivity_sync,
    )

    run_id = f"{today.isoformat()}T00:00:00"
    upsert_drivers_sync(mongo_ids, provider_ids, today, is_ecr_flags, cities)
    current_n, _ = upsert_predictions_sync(run_id, raw_rows, today)
    save_pipeline_run_sync(run_meta)

    with_mongo = sum(1 for mid in mongo_ids.values() if mid.strip())
    with_city  = sum(1 for c in (cities or {}).values() if c)
    print(f"      dim_drivers: {len(provider_ids):,} drivers ({with_mongo:,} with mongo_id, {with_city:,} with city)")
    print(f"      predictions_current: {current_n:,} rows")

    if rain_sensitivities:
        n_sens = upsert_rain_sensitivity_sync(rain_sensitivities)
        valid = sum(1 for v in rain_sensitivities.values() if v.get("sensitivity") is not None)
        print(f"      rain_sensitivity: {valid:,} valid / {n_sens:,} Caracas drivers")


def sync_from_latest_csv(data_dir: Path | None = None) -> tuple[int, int]:
    """Upsert predictions_current from the newest raw CSV and enrich dim_drivers."""
    from infrastructure.database.postgresql_adapter import (
        upsert_drivers_sync,
        upsert_predictions_sync,
    )

    if data_dir is None:
        from infrastructure.config.settings import get_settings
        data_dir = get_settings().data_dir

    raw_dir = data_dir / "raw"
    files = sorted(glob.glob(str(raw_dir / "ecr_driver_forecast_raw_*.csv")))
    if not files:
        raise FileNotFoundError(f"No raw CSV files in {raw_dir}")

    latest = Path(files[-1])
    print(f"[sync_postgres] Importing {latest.name}...")

    with latest.open(newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))

    if not rows:
        raise ValueError(f"CSV is empty: {latest}")

    mongo_ids: dict[int, str] = {}
    provider_ids: set[int] = set()
    for row in rows:
        pid = int(row["provider_id"])
        provider_ids.add(pid)
        mid = (row.get("mongo_id") or "").strip()
        if mid:
            mongo_ids[pid] = mid

    run_date = dt.date.fromisoformat(rows[0]["forecast_date"])
    run_id = f"{run_date.isoformat()}T00:00:00"

    upsert_drivers_sync(mongo_ids, sorted(provider_ids), run_date)
    current_n, history_n = upsert_predictions_sync(run_id, rows, run_date)
    print(f"  [OK] dim_drivers ({len(mongo_ids)} with mongo_id), predictions={current_n}")
    return len(mongo_ids), current_n


def main() -> None:
    parser = argparse.ArgumentParser(description="Sync mongo_ids and predictions to PostgreSQL")
    parser.add_argument("--mongo-ids-only", action="store_true", help="Only backfill dim_drivers.mongo_id")
    parser.add_argument("--from-latest-csv", action="store_true", help="Import latest raw CSV into PostgreSQL")
    parser.add_argument("--full-hist", action="store_true", help="Query full historical Redshift window if cache is missing")
    parser.add_argument("--today", default=None, help="Reference date YYYY-MM-DD")
    args = parser.parse_args()

    today = dt.date.fromisoformat(args.today) if args.today else None

    if args.from_latest_csv:
        sync_from_latest_csv()
    elif args.mongo_ids_only or not (args.mongo_ids_only or args.from_latest_csv):
        sync_mongo_ids(today, allow_hist_query=args.full_hist)
    else:
        parser.print_help()
        sys.exit(1)


if __name__ == "__main__":
    main()
