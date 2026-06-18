#!/usr/bin/env python3
"""
import_climate_historical.py — Load Caracas H3 climate CSV into PostgreSQL.

Imports:
  1. dim_climate_hexagons  — 42 H3 cells (point_index + coordinates)
  2. climate_historical    — hourly UTC rows with rain / precipitation / probability

Usage:
    python backend/db/import_climate_historical.py [path/to/climate_historical.csv]

Environment:
    DATABASE_URL or DATABASE_URL_SYNC — PostgreSQL DSN (sync, no +asyncpg)
"""
from __future__ import annotations

import csv
import os
import sys
from pathlib import Path

import psycopg2
import psycopg2.extras

DEFAULT_CSV = (
    Path.home()
    / "Ridery/RESPALDO/documentos/ridery/Archive 3/reuniones/climate_historical.csv"
)

DATABASE_URL = (
    os.environ.get("DATABASE_URL_SYNC")
    or os.environ.get("DATABASE_URL", "").replace("postgresql+asyncpg://", "postgresql://")
    .replace("+asyncpg", "")
)


def _parse_probability(raw: str) -> float | None:
    value = (raw or "").strip()
    if not value:
        return None
    prob = float(value)
    # Source CSV uses 0–100 after mid-2025; early rows use 0 when present.
    return prob / 100.0 if prob > 1.0 else prob


def _parse_float(raw: str) -> float | None:
    value = (raw or "").strip()
    return float(value) if value else None


def load_hexagons(rows: list[dict]) -> list[dict]:
    seen: dict[str, dict] = {}
    for row in rows:
        h3 = row["hexagono"].strip()
        if h3 not in seen:
            seen[h3] = {
                "h3_index": h3,
                "point_index": int(row["point_index"]),
                "latitude": float(row["latitude"]),
                "longitude": float(row["longitude"]),
                "latitude_api": float(row["latitude_api"]),
                "longitude_api": float(row["longitude_api"]),
                "city": "caracas",
            }
    return list(seen.values())


def load_observations(rows: list[dict]) -> list[dict]:
    records = []
    for row in rows:
        records.append({
            "h3_index": row["hexagono"].strip(),
            "observed_at_utc": row["date"].strip(),
            "rain": _parse_float(row.get("rain", "")),
            "precipitation": _parse_float(row.get("precipitation", "")),
            "precipitation_probability": _parse_probability(row.get("precipitation_probability", "")),
        })
    return records


def read_csv(path: Path) -> list[dict]:
    with open(path, newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def upsert_hexagons(conn, hexagons: list[dict]) -> None:
    with conn.cursor() as cur:
        psycopg2.extras.execute_batch(
            cur,
            """
            INSERT INTO dim_climate_hexagons
                (h3_index, point_index, latitude, longitude,
                 latitude_api, longitude_api, city)
            VALUES
                (%(h3_index)s, %(point_index)s, %(latitude)s, %(longitude)s,
                 %(latitude_api)s, %(longitude_api)s, %(city)s)
            ON CONFLICT (h3_index) DO UPDATE SET
                point_index    = EXCLUDED.point_index,
                latitude       = EXCLUDED.latitude,
                longitude      = EXCLUDED.longitude,
                latitude_api   = EXCLUDED.latitude_api,
                longitude_api  = EXCLUDED.longitude_api
            """,
            hexagons,
            page_size=100,
        )
    conn.commit()


def insert_observations(conn, records: list[dict], batch_size: int = 5000) -> int:
    total = 0
    with conn.cursor() as cur:
        for start in range(0, len(records), batch_size):
            batch = records[start : start + batch_size]
            psycopg2.extras.execute_batch(
                cur,
                """
                INSERT INTO climate_historical
                    (h3_index, observed_at_utc, rain, precipitation, precipitation_probability)
                VALUES
                    (%(h3_index)s, %(observed_at_utc)s, %(rain)s,
                     %(precipitation)s, %(precipitation_probability)s)
                ON CONFLICT (h3_index, observed_at_utc) DO UPDATE SET
                    rain                      = EXCLUDED.rain,
                    precipitation             = EXCLUDED.precipitation,
                    precipitation_probability = EXCLUDED.precipitation_probability
                """,
                batch,
                page_size=1000,
            )
            conn.commit()
            total += len(batch)
            print(f"  … {total:,} / {len(records):,} rows", flush=True)
    return total


def main() -> None:
    csv_path = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_CSV
    if not csv_path.exists():
        print(f"ERROR: CSV not found: {csv_path}")
        sys.exit(1)
    if not DATABASE_URL:
        print("ERROR: Set DATABASE_URL or DATABASE_URL_SYNC")
        sys.exit(1)

    print("=" * 60)
    print("Climate historical import → PostgreSQL")
    print(f"  CSV: {csv_path}")
    print("=" * 60)

    print("\n[1/3] Reading CSV…")
    rows = read_csv(csv_path)
    print(f"  {len(rows):,} data rows")

    hexagons = load_hexagons(rows)
    observations = load_observations(rows)
    print(f"  {len(hexagons)} H3 hexagons")

    conn = psycopg2.connect(DATABASE_URL)
    try:
        print("\n[2/3] Upserting dim_climate_hexagons…")
        upsert_hexagons(conn, hexagons)
        print(f"  {len(hexagons)} hexagons ready")

        print("\n[3/3] Loading climate_historical…")
        inserted = insert_observations(conn, observations)
        print(f"  {inserted:,} observations loaded")
    finally:
        conn.close()

    print("\n" + "=" * 60)
    print("Import complete.")
    print("=" * 60)


if __name__ == "__main__":
    main()
