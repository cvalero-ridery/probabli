"""
climate_repository.py — Read hexagons and upsert climate_historical rows.
"""

from __future__ import annotations

import datetime as dt

import psycopg2
import psycopg2.extras

from infrastructure.config.timezone import CARACAS_TZ_NAME
from infrastructure.database.postgresql_adapter import _sync_dsn


def load_hexagons() -> list[dict]:
    """Return all rows from dim_climate_hexagons."""
    conn = psycopg2.connect(_sync_dsn())
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("""
                SELECT h3_index, point_index, city,
                       latitude_api, longitude_api
                FROM dim_climate_hexagons
                ORDER BY point_index
            """)
            return [dict(row) for row in cur.fetchall()]
    finally:
        conn.close()


def upsert_observations(records: list[dict]) -> int:
    """Insert or update climate_historical rows. Returns row count."""
    if not records:
        return 0

    conn = psycopg2.connect(_sync_dsn())
    try:
        with conn.cursor() as cur:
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
                records,
                page_size=500,
            )
            conn.commit()
        return len(records)
    finally:
        conn.close()


def coverage_for_date(target_date: dt.date) -> dict:
    """Count hourly rows per hexagon for a Caracas calendar day.

    Returns
    -------
    dict with keys: hexagon_count, rows_found, rows_expected, by_hexagon, complete
    """
    conn = psycopg2.connect(_sync_dsn())
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("SELECT COUNT(*) AS n FROM dim_climate_hexagons")
            hex_count = int(cur.fetchone()["n"])

            cur.execute(
                f"""
                SELECT ch.h3_index, COUNT(*) AS hour_count
                FROM climate_historical ch
                WHERE (ch.observed_at_utc AT TIME ZONE '{CARACAS_TZ_NAME}')::date = %s
                GROUP BY ch.h3_index
                ORDER BY ch.h3_index
                """,
                (target_date,),
            )
            by_hex = {row["h3_index"]: int(row["hour_count"]) for row in cur.fetchall()}
    finally:
        conn.close()

    rows_found = sum(by_hex.values())
    rows_expected = hex_count * 24
    complete = len(by_hex) == hex_count and all(c == 24 for c in by_hex.values())

    return {
        "hexagon_count": hex_count,
        "rows_found": rows_found,
        "rows_expected": rows_expected,
        "by_hexagon": by_hex,
        "complete": complete,
        "hexagons_with_gaps": [
            h3 for h3, cnt in by_hex.items() if cnt != 24
        ],
        "hexagons_missing": hex_count - len(by_hex),
    }


def upsert_forecast(records: list[dict]) -> int:
    """Insert or update climate_forecast rows. Returns row count."""
    if not records:
        return 0

    conn = psycopg2.connect(_sync_dsn())
    try:
        with conn.cursor() as cur:
            psycopg2.extras.execute_batch(
                cur,
                """
                INSERT INTO climate_forecast
                    (h3_index, observed_at_utc, rain, precipitation,
                     precipitation_probability, fetched_at)
                VALUES
                    (%(h3_index)s, %(observed_at_utc)s, %(rain)s,
                     %(precipitation)s, %(precipitation_probability)s, NOW())
                ON CONFLICT (h3_index, observed_at_utc) DO UPDATE SET
                    rain                      = EXCLUDED.rain,
                    precipitation             = EXCLUDED.precipitation,
                    precipitation_probability = EXCLUDED.precipitation_probability,
                    fetched_at                = NOW()
                """,
                records,
                page_size=500,
            )
            conn.commit()
        return len(records)
    finally:
        conn.close()


def prune_stale_forecast() -> int:
    """Delete forecast rows whose observed_at_utc is in the past."""
    conn = psycopg2.connect(_sync_dsn())
    try:
        with conn.cursor() as cur:
            cur.execute(f"""
                DELETE FROM climate_forecast
                WHERE (observed_at_utc AT TIME ZONE '{CARACAS_TZ_NAME}') <
                      date_trunc('hour', NOW() AT TIME ZONE '{CARACAS_TZ_NAME}')
            """)
            deleted = cur.rowcount
            conn.commit()
        return deleted
    finally:
        conn.close()


def latest_forecast_fetched_at() -> dt.datetime | None:
    """Return the most recent fetched_at from climate_forecast."""
    conn = psycopg2.connect(_sync_dsn())
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT MAX(fetched_at) FROM climate_forecast")
            row = cur.fetchone()
            return row[0] if row and row[0] else None
    finally:
        conn.close()
