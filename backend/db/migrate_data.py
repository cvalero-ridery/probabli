#!/usr/bin/env python3
"""
migrate_data.py — One-time migration of existing data into PostgreSQL.

Imports:
  1. dim_drivers     — from all provider_ids found in raw CSVs
  2. fact_pipeline_runs — from SQLite prediction_runs table (if exists)
  3. predictions_current — from the latest raw CSV (most recent file by date)
  4. predictions_history — from ALL raw CSVs
  5. fact_push_notifications — from SQLite push_notifications table (if exists)

Usage (inside Docker, from /app directory):
    python backend/db/migrate_data.py
"""
from __future__ import annotations

import csv
import datetime as dt
import glob
import os
import re
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

import psycopg2
import psycopg2.extras

DATABASE_URL = os.environ.get("DATABASE_URL", "").replace("postgresql+asyncpg://", "postgresql://")
DATA_DIR     = Path(os.environ.get("DATA_DIR", "/app/data"))
RAW_DIR      = DATA_DIR / "raw"
SQLITE_PATH  = DATA_DIR / "db" / "predictions_history.db"


def get_pg_conn():
    return psycopg2.connect(DATABASE_URL)


def parse_csv_date_range(filename: str) -> tuple[dt.date, dt.date] | None:
    """Parse start/end dates from filename like ecr_driver_forecast_raw_2026-06-16_to_2026-06-20.csv"""
    m = re.search(r'(\d{4}-\d{2}-\d{2})_to_(\d{4}-\d{2}-\d{2})', filename)
    if not m:
        return None
    return dt.date.fromisoformat(m.group(1)), dt.date.fromisoformat(m.group(2))


def read_raw_csv(path: Path) -> list[dict]:
    with open(path, newline='', encoding='utf-8') as f:
        return list(csv.DictReader(f))


def migrate_drivers(conn, all_rows: list[dict]) -> int:
    """Insert all unique provider_ids into dim_drivers."""
    seen: dict[int, dict] = {}
    for row in all_rows:
        pid = int(row["provider_id"])
        if pid not in seen:
            seen[pid] = {
                "provider_id": pid,
                "mongo_id": row.get("mongo_id", ""),
                "first_seen_date": row.get("forecast_date", dt.date.today().isoformat()),
            }

    records = list(seen.values())
    with conn.cursor() as cur:
        psycopg2.extras.execute_batch(cur, """
            INSERT INTO dim_drivers (provider_id, mongo_id, first_seen_date, last_seen_date)
            VALUES (%(provider_id)s, %(mongo_id)s, %(first_seen_date)s, %(first_seen_date)s)
            ON CONFLICT (provider_id) DO UPDATE SET
                mongo_id = CASE
                    WHEN EXCLUDED.mongo_id != '' THEN EXCLUDED.mongo_id
                    ELSE dim_drivers.mongo_id
                END,
                last_seen_date = EXCLUDED.last_seen_date,
                updated_at     = NOW()
        """, records, page_size=1000)
        conn.commit()
    print(f"  Drivers: {len(records)} upserted")
    return len(records)


def migrate_predictions_history(conn, csv_files: list[Path]) -> int:
    """Import all raw CSV files into predictions_history."""
    total = 0
    for csv_path in csv_files:
        date_range = parse_csv_date_range(csv_path.name)
        if not date_range:
            print(f"  Skipping {csv_path.name} (can't parse dates)")
            continue
        run_date, _ = date_range
        run_id = f"{run_date.isoformat()}T00:00:00"

        rows = read_raw_csv(csv_path)
        if not rows:
            continue

        records = []
        for row in rows:
            records.append({
                "run_id": run_id,
                "run_date": run_date.isoformat(),
                "provider_id": int(row["provider_id"]),
                "forecast_date": row["forecast_date"],
                "hour_of_day": int(row["hour_of_day"]),
                "probability_base": float(row.get("probability_base") or row.get("probability_connected") or 0),
                "probability_connected": float(row.get("probability_connected") or 0),
                "activity_state": row.get("activity_state", "active"),
                "activity_confidence": float(row.get("activity_confidence") or 1.0),
                "days_active_14d": int(row.get("days_active_14d") or 0),
                "driver_tenure_days": int(row.get("driver_tenure_days") or 0),
                "context_bucket": row.get("context_bucket", "normal"),
                "used_bucket": row.get("used_bucket", "normal"),
            })

        with conn.cursor() as cur:
            psycopg2.extras.execute_batch(cur, """
                INSERT INTO predictions_history
                    (run_id, run_date, provider_id, forecast_date, hour_of_day,
                     probability_base, probability_connected, activity_state,
                     activity_confidence, days_active_14d, driver_tenure_days,
                     context_bucket, used_bucket)
                VALUES
                    (%(run_id)s, %(run_date)s, %(provider_id)s, %(forecast_date)s, %(hour_of_day)s,
                     %(probability_base)s, %(probability_connected)s, %(activity_state)s,
                     %(activity_confidence)s, %(days_active_14d)s, %(driver_tenure_days)s,
                     %(context_bucket)s, %(used_bucket)s)
                ON CONFLICT DO NOTHING
            """, records, page_size=2000)
            conn.commit()

        total += len(records)
        print(f"  History: {csv_path.name} → {len(records)} rows")

    return total


def migrate_predictions_current(conn, latest_csv: Path) -> int:
    """Import the most recent CSV into predictions_current (UPSERT)."""
    date_range = parse_csv_date_range(latest_csv.name)
    if not date_range:
        print(f"  Cannot parse date from {latest_csv.name}")
        return 0

    run_date, _ = date_range
    run_id = f"{run_date.isoformat()}T00:00:00"

    rows = read_raw_csv(latest_csv)
    records = []
    for row in rows:
        records.append({
            "provider_id": int(row["provider_id"]),
            "forecast_date": row["forecast_date"],
            "hour_of_day": int(row["hour_of_day"]),
            "run_id": run_id,
            "probability_base": float(row.get("probability_base") or row.get("probability_connected") or 0),
            "probability_connected": float(row.get("probability_connected") or 0),
            "activity_state": row.get("activity_state", "active"),
            "activity_confidence": float(row.get("activity_confidence") or 1.0),
            "days_active_14d": int(row.get("days_active_14d") or 0),
            "driver_tenure_days": int(row.get("driver_tenure_days") or 0),
            "context_bucket": row.get("context_bucket", "normal"),
            "used_bucket": row.get("used_bucket", "normal"),
        })

    with conn.cursor() as cur:
        psycopg2.extras.execute_batch(cur, """
            INSERT INTO predictions_current
                (provider_id, forecast_date, hour_of_day, run_id, run_timestamp,
                 probability_base, probability_connected, activity_state,
                 activity_confidence, days_active_14d, driver_tenure_days,
                 context_bucket, used_bucket)
            VALUES
                (%(provider_id)s, %(forecast_date)s, %(hour_of_day)s, %(run_id)s, NOW(),
                 %(probability_base)s, %(probability_connected)s, %(activity_state)s,
                 %(activity_confidence)s, %(days_active_14d)s, %(driver_tenure_days)s,
                 %(context_bucket)s, %(used_bucket)s)
            ON CONFLICT (provider_id, forecast_date, hour_of_day) DO UPDATE SET
                run_id                = EXCLUDED.run_id,
                run_timestamp         = NOW(),
                probability_base      = EXCLUDED.probability_base,
                probability_connected = EXCLUDED.probability_connected,
                activity_state        = EXCLUDED.activity_state,
                activity_confidence   = EXCLUDED.activity_confidence,
                days_active_14d       = EXCLUDED.days_active_14d,
                driver_tenure_days    = EXCLUDED.driver_tenure_days,
                context_bucket        = EXCLUDED.context_bucket,
                used_bucket           = EXCLUDED.used_bucket
        """, records, page_size=2000)
        conn.commit()

    print(f"  Current: {latest_csv.name} → {len(records)} rows upserted")
    return len(records)


def migrate_pipeline_runs_from_sqlite(conn) -> int:
    """Import prediction_runs from SQLite into fact_pipeline_runs."""
    if not SQLITE_PATH.exists():
        print("  SQLite DB not found, skipping pipeline runs migration")
        return 0

    sqlite_conn = sqlite3.connect(SQLITE_PATH)
    sqlite_conn.row_factory = sqlite3.Row

    try:
        rows = sqlite_conn.execute("SELECT * FROM prediction_runs").fetchall()
    except Exception as e:
        print(f"  Cannot read prediction_runs from SQLite: {e}")
        sqlite_conn.close()
        return 0

    records = []
    for row in rows:
        records.append({
            "run_id": row["run_id"],
            "hist_start": row["hist_start"] if "hist_start" in row.keys() else None,
            "hist_end": row["hist_end"] if "hist_end" in row.keys() else None,
            "recent_start": row["recent_start"] if "recent_start" in row.keys() else None,
            "recent_end": row["recent_end"] if "recent_end" in row.keys() else None,
            "recency_weight": row["recency_weight"] if "recency_weight" in row.keys() else None,
            "driver_count": row["driver_count"] if "driver_count" in row.keys() else None,
            "forecast_window_start": row["forecast_window_start"] if "forecast_window_start" in row.keys() else None,
            "forecast_window_end": row["forecast_window_end"] if "forecast_window_end" in row.keys() else None,
        })

    sqlite_conn.close()

    if not records:
        return 0

    with conn.cursor() as cur:
        psycopg2.extras.execute_batch(cur, """
            INSERT INTO fact_pipeline_runs
                (run_id, hist_start, hist_end, recent_start, recent_end,
                 recency_weight, driver_count, forecast_window_start, forecast_window_end)
            VALUES
                (%(run_id)s, %(hist_start)s, %(hist_end)s, %(recent_start)s, %(recent_end)s,
                 %(recency_weight)s, %(driver_count)s, %(forecast_window_start)s, %(forecast_window_end)s)
            ON CONFLICT (run_id) DO NOTHING
        """, records, page_size=500)
        conn.commit()

    print(f"  Pipeline runs: {len(records)} migrated from SQLite")
    return len(records)


def migrate_push_notifications_from_sqlite(conn) -> int:
    """Import push_notifications from SQLite into fact_push_notifications."""
    if not SQLITE_PATH.exists():
        return 0

    sqlite_conn = sqlite3.connect(SQLITE_PATH)
    sqlite_conn.row_factory = sqlite3.Row

    try:
        rows = sqlite_conn.execute("SELECT * FROM push_notifications").fetchall()
    except Exception as e:
        print(f"  Cannot read push_notifications from SQLite: {e}")
        sqlite_conn.close()
        return 0

    sqlite_conn.close()

    if not rows:
        print("  Push notifications: 0 rows in SQLite")
        return 0

    # First ensure all provider_ids exist in dim_drivers
    pids = list({int(r["provider_id"]) for r in rows})
    with conn.cursor() as cur:
        psycopg2.extras.execute_batch(cur, """
            INSERT INTO dim_drivers (provider_id) VALUES (%s)
            ON CONFLICT (provider_id) DO NOTHING
        """, [(p,) for p in pids])
        conn.commit()

    records = []
    for row in rows:
        records.append({
            "sent_at": row["sent_at"] if "sent_at" in row.keys() and row["sent_at"] else dt.datetime.now().isoformat(),
            "target_date": row["target_date"] if "target_date" in row.keys() and row["target_date"] else dt.date.today().isoformat(),
            "target_hour": int(row["target_hour"]) if "target_hour" in row.keys() and row["target_hour"] is not None else 0,
            "provider_id": int(row["provider_id"]),
            "mongo_id": row["mongo_id"] if "mongo_id" in row.keys() and row["mongo_id"] else "",
            "title": row["title"] if "title" in row.keys() and row["title"] else "",
            "alert_text": row["alert_text"] if "alert_text" in row.keys() and row["alert_text"] else "",
        })

    with conn.cursor() as cur:
        psycopg2.extras.execute_batch(cur, """
            INSERT INTO fact_push_notifications
                (sent_at, target_date, target_hour, provider_id, mongo_id, title, alert_text)
            VALUES
                (%(sent_at)s, %(target_date)s, %(target_hour)s, %(provider_id)s,
                 %(mongo_id)s, %(title)s, %(alert_text)s)
        """, records, page_size=500)
        conn.commit()

    print(f"  Push notifications: {len(records)} migrated from SQLite")
    return len(records)


def refresh_materialized_view(conn):
    with conn.cursor() as cur:
        cur.execute("REFRESH MATERIALIZED VIEW CONCURRENTLY mv_fleet_summary")
        conn.commit()
    print("  Materialized view mv_fleet_summary refreshed")


def main():
    print("=" * 60)
    print("prob-connect data migration: CSV + SQLite → PostgreSQL")
    print("=" * 60)

    # Find all raw CSVs
    raw_csvs = sorted(RAW_DIR.glob("ecr_driver_forecast_raw_*.csv"))
    if not raw_csvs:
        print(f"ERROR: No raw CSVs found in {RAW_DIR}")
        sys.exit(1)

    print(f"\nFound {len(raw_csvs)} raw CSV files:")
    for f in raw_csvs:
        print(f"  {f.name}")

    # The latest CSV = most recent by filename date
    latest_csv = max(raw_csvs, key=lambda p: p.name)
    print(f"\nLatest CSV (for predictions_current): {latest_csv.name}")

    # Read all rows from all CSVs (for driver extraction)
    print("\n[1/6] Reading all CSVs...")
    all_rows = []
    for csv_path in raw_csvs:
        all_rows.extend(read_raw_csv(csv_path))
    print(f"  Total rows across all CSVs: {len(all_rows):,}")

    conn = get_pg_conn()

    try:
        print("\n[2/6] Migrating drivers (dim_drivers)...")
        migrate_drivers(conn, all_rows)

        print("\n[3/6] Migrating pipeline runs from SQLite (fact_pipeline_runs)...")
        migrate_pipeline_runs_from_sqlite(conn)

        print("\n[4/6] Migrating predictions history (predictions_history)...")
        migrate_predictions_history(conn, raw_csvs)

        print("\n[5/6] Migrating current predictions (predictions_current)...")
        migrate_predictions_current(conn, latest_csv)

        print("\n[6/6] Migrating push notifications from SQLite...")
        migrate_push_notifications_from_sqlite(conn)

        print("\n[7/7] Refreshing materialized view...")
        refresh_materialized_view(conn)

    finally:
        conn.close()

    print("\n" + "=" * 60)
    print("Migration complete!")
    print("=" * 60)


if __name__ == "__main__":
    main()
