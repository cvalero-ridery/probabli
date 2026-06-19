"""
postgresql_adapter.py — PostgreSQL data access layer.

Provides async read methods for the FastAPI layer and sync write methods
for the pipeline runner (which uses psycopg2 for compatibility).

All async methods expect an asyncpg connection (passed in or acquired from pool).
All sync methods use psycopg2.
"""
from __future__ import annotations

from infrastructure.config.timezone import CARACAS_TZ_NAME

import datetime as dt
import logging
import os
from pathlib import Path
from typing import Any

import asyncpg
import psycopg2
import psycopg2.extras

from infrastructure.config.settings import get_settings

logger = logging.getLogger(__name__)


def _sync_dsn() -> str:
    """Return a psycopg2-compatible DSN (no +asyncpg scheme)."""
    url = get_settings().database_url
    return url.replace("postgresql+asyncpg://", "postgresql://")


def _apply_car_rental_gate(cur: psycopg2.extensions.cursor) -> int:
    """Zero probability_live_adjusted for drivers without an assigned car (status=1).

    Only runs when TRACKER_CAR_GATE_ENABLED is true and car_rentals_status exists
    with at least one row (avoids zeroing the fleet before the tracker bootstraps).
    """
    if not get_settings().tracker_car_gate_enabled:
        return 0

    cur.execute(
        "SELECT to_regclass('public.car_rentals_status') IS NOT NULL AS table_exists"
    )
    row = cur.fetchone()
    if not row or not row[0]:
        return 0

    cur.execute("SELECT EXISTS (SELECT 1 FROM car_rentals_status LIMIT 1) AS has_rows")
    exists_row = cur.fetchone()
    if not exists_row or not exists_row[0]:
        return 0

    cur.execute(
        """
        UPDATE predictions_current
        SET probability_live_adjusted = 0,
            live_adjusted_at = NOW()
        WHERE provider_id NOT IN (
            SELECT DISTINCT driver_unique_id
            FROM car_rentals_status
            WHERE status = 1 AND driver_unique_id IS NOT NULL
        )
        """
    )
    return cur.rowcount


def _as_date(value: str | dt.date) -> dt.date:
    """Convert ISO date strings to datetime.date for asyncpg DATE parameters."""
    if isinstance(value, dt.date):
        return value
    return dt.date.fromisoformat(value)


# ─────────────────────────────────────────────────────────────
#  Async read methods — used by FastAPI routes
# ─────────────────────────────────────────────────────────────

async def get_predictions(
    pool: asyncpg.Pool,
    forecast_date: str,
    driver_id: int | None = None,
    min_probability: float = 0.0,
) -> list[dict[str, Any]]:
    """Return per-driver hourly predictions for a given date.

    Returns list of dicts with keys:
        provider_id, mongo_id, forecast_date, hour_of_day,
        probability_base, probability_connected,
        activity_state, context_bucket, used_bucket,
        days_active_14d, driver_tenure_days
    """
    forecast_date_val = _as_date(forecast_date)
    filters = ["pc.forecast_date = $1"]
    params: list[Any] = [forecast_date_val]
    idx = 2

    if driver_id is not None:
        filters.append(f"pc.provider_id = ${idx}")
        params.append(driver_id)
        idx += 1

    if min_probability > 0:
        # Subquery: only include drivers where MAX hour prob >= threshold
        filters.append(f"""
            pc.provider_id IN (
                SELECT provider_id FROM predictions_current
                WHERE forecast_date = $1
                GROUP BY provider_id
                HAVING MAX(probability_connected) >= ${idx}
            )
        """)
        params.append(min_probability)
        idx += 1

    where = " AND ".join(filters)

    query = f"""
        SELECT
            pc.provider_id,
            COALESCE(d.mongo_id, '')          AS mongo_id,
            COALESCE(d.is_ecr, TRUE)          AS is_ecr,
            COALESCE(d.city, '')              AS city,
            d.rain_sensitivity,
            COALESCE(car.has_car_assigned, FALSE) AS has_car_assigned,
            pc.forecast_date::TEXT            AS forecast_date,
            pc.hour_of_day,
            pc.probability_base,
            pc.probability_connected,
            pc.probability_rain_adjusted,
            pc.probability_live_adjusted,
            pc.live_adjusted_at,
            pc.activity_state,
            pc.activity_confidence,
            pc.days_active_14d,
            pc.driver_tenure_days,
            pc.context_bucket,
            pc.used_bucket
        FROM predictions_current pc
        LEFT JOIN dim_drivers d USING (provider_id)
        LEFT JOIN (
            SELECT driver_unique_id, BOOL_OR(status = 1) AS has_car_assigned
            FROM car_rentals_status
            GROUP BY driver_unique_id
        ) car ON car.driver_unique_id = pc.provider_id
        WHERE {where}
        ORDER BY pc.provider_id, pc.hour_of_day
    """

    async with pool.acquire() as conn:
        rows = await conn.fetch(query, *params)

    return [dict(r) for r in rows]


async def get_distinct_cities(pool: asyncpg.Pool) -> list[str]:
    """Return distinct non-empty city names from dim_drivers."""
    async with pool.acquire() as conn:
        rows = await conn.fetch("""
            SELECT DISTINCT TRIM(city) AS city
            FROM dim_drivers
            WHERE city IS NOT NULL AND TRIM(city) <> ''
            ORDER BY city
        """)
    return [str(r["city"]) for r in rows]


async def get_fleet_summary(
    pool: asyncpg.Pool,
    forecast_date: str,
) -> list[dict[str, Any]]:
    """Return fleet-wide aggregated summary per hour for a given date.

    Reads from the materialized view mv_fleet_summary for performance.
    Falls back to a direct query if the view has no data for the date.
    """
    forecast_date_val = _as_date(forecast_date)

    async with pool.acquire() as conn:
        rows = await conn.fetch("""
            SELECT
                hour_of_day,
                context_bucket,
                driver_count,
                ROUND(avg_probability::NUMERIC, 4)    AS avg_probability,
                ROUND(expected_connected::NUMERIC, 2) AS expected_connected,
                active_count,
                drifting_count,
                inactive_count
            FROM mv_fleet_summary
            WHERE forecast_date = $1
            ORDER BY hour_of_day
        """, forecast_date_val)

    if not rows:
        # Fallback: query directly (view not yet refreshed)
        async with pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT
                    hour_of_day,
                    context_bucket,
                    COUNT(DISTINCT provider_id) AS driver_count,
                    ROUND(AVG(
                        COALESCE(probability_live_adjusted, probability_rain_adjusted, probability_connected)
                    )::NUMERIC, 4) AS avg_probability,
                    ROUND(SUM(
                        COALESCE(probability_live_adjusted, probability_rain_adjusted, probability_connected)
                    )::NUMERIC, 2) AS expected_connected,
                    COUNT(*) FILTER (WHERE activity_state = 'active')            AS active_count,
                    COUNT(*) FILTER (WHERE activity_state = 'drifting')          AS drifting_count,
                    COUNT(*) FILTER (WHERE activity_state = 'inactive')          AS inactive_count
                FROM predictions_current
                WHERE forecast_date = $1
                GROUP BY hour_of_day, context_bucket
                ORDER BY hour_of_day
            """, forecast_date_val)

    return [dict(r) for r in rows]


async def get_drivers(
    pool: asyncpg.Pool,
    forecast_date: str,
) -> list[dict[str, Any]]:
    """Return one record per driver for the given forecast date.

    Computes shift_block as the 5-hour window with highest avg probability.
    """
    async with pool.acquire() as conn:
        rows = await conn.fetch("""
            SELECT
                pc.provider_id,
                COALESCE(d.mongo_id, '')  AS mongo_id,
                COALESCE(d.city, '')      AS city,
                d.rain_sensitivity,
                COALESCE(car.has_car_assigned, FALSE) AS has_car_assigned,
                MAX(pc.activity_state)    AS activity_state,
                MAX(pc.days_active_14d)   AS days_active_14d,
                MAX(pc.driver_tenure_days) AS driver_tenure_days,
                -- Shift block: window with highest avg probability
                CASE
                    WHEN MAX(CASE WHEN pc.hour_of_day BETWEEN 15 AND 19 THEN pc.probability_connected END)
                         >= GREATEST(
                             COALESCE(MAX(CASE WHEN pc.hour_of_day BETWEEN  0 AND  5 THEN pc.probability_connected END), 0),
                             COALESCE(MAX(CASE WHEN pc.hour_of_day BETWEEN  6 AND 10 THEN pc.probability_connected END), 0),
                             COALESCE(MAX(CASE WHEN pc.hour_of_day BETWEEN 11 AND 14 THEN pc.probability_connected END), 0),
                             COALESCE(MAX(CASE WHEN pc.hour_of_day BETWEEN 15 AND 19 THEN pc.probability_connected END), 0),
                             COALESCE(MAX(CASE WHEN pc.hour_of_day BETWEEN 20 AND 23 THEN pc.probability_connected END), 0)
                         )
                    THEN 'Afternoon'
                    WHEN MAX(CASE WHEN pc.hour_of_day BETWEEN 20 AND 23 THEN pc.probability_connected END)
                         >= GREATEST(
                             COALESCE(MAX(CASE WHEN pc.hour_of_day BETWEEN  0 AND  5 THEN pc.probability_connected END), 0),
                             COALESCE(MAX(CASE WHEN pc.hour_of_day BETWEEN  6 AND 10 THEN pc.probability_connected END), 0),
                             COALESCE(MAX(CASE WHEN pc.hour_of_day BETWEEN 11 AND 14 THEN pc.probability_connected END), 0),
                             COALESCE(MAX(CASE WHEN pc.hour_of_day BETWEEN 15 AND 19 THEN pc.probability_connected END), 0),
                             COALESCE(MAX(CASE WHEN pc.hour_of_day BETWEEN 20 AND 23 THEN pc.probability_connected END), 0)
                         )
                    THEN 'Night'
                    WHEN MAX(CASE WHEN pc.hour_of_day BETWEEN  6 AND 10 THEN pc.probability_connected END)
                         >= GREATEST(
                             COALESCE(MAX(CASE WHEN pc.hour_of_day BETWEEN  0 AND  5 THEN pc.probability_connected END), 0),
                             COALESCE(MAX(CASE WHEN pc.hour_of_day BETWEEN  6 AND 10 THEN pc.probability_connected END), 0),
                             COALESCE(MAX(CASE WHEN pc.hour_of_day BETWEEN 11 AND 14 THEN pc.probability_connected END), 0),
                             COALESCE(MAX(CASE WHEN pc.hour_of_day BETWEEN 15 AND 19 THEN pc.probability_connected END), 0),
                             COALESCE(MAX(CASE WHEN pc.hour_of_day BETWEEN 20 AND 23 THEN pc.probability_connected END), 0)
                         )
                    THEN 'Morning'
                    WHEN MAX(CASE WHEN pc.hour_of_day BETWEEN 11 AND 14 THEN pc.probability_connected END)
                         >= GREATEST(
                             COALESCE(MAX(CASE WHEN pc.hour_of_day BETWEEN  0 AND  5 THEN pc.probability_connected END), 0),
                             COALESCE(MAX(CASE WHEN pc.hour_of_day BETWEEN  6 AND 10 THEN pc.probability_connected END), 0),
                             COALESCE(MAX(CASE WHEN pc.hour_of_day BETWEEN 11 AND 14 THEN pc.probability_connected END), 0),
                             COALESCE(MAX(CASE WHEN pc.hour_of_day BETWEEN 15 AND 19 THEN pc.probability_connected END), 0),
                             COALESCE(MAX(CASE WHEN pc.hour_of_day BETWEEN 20 AND 23 THEN pc.probability_connected END), 0)
                         )
                    THEN 'Midday'
                    WHEN MAX(pc.probability_connected) < 0.02
                    THEN 'Undetermined'
                    ELSE 'Dawn'
                END AS shift_block
            FROM predictions_current pc
            LEFT JOIN dim_drivers d USING (provider_id)
            LEFT JOIN (
                SELECT driver_unique_id, BOOL_OR(status = 1) AS has_car_assigned
                FROM car_rentals_status
                GROUP BY driver_unique_id
            ) car ON car.driver_unique_id = pc.provider_id
            WHERE pc.forecast_date = $1
            GROUP BY pc.provider_id, d.mongo_id, d.city, d.rain_sensitivity, car.has_car_assigned
            ORDER BY pc.provider_id
        """, _as_date(forecast_date))

    return [dict(r) for r in rows]


async def get_last_pipeline_run(pool: asyncpg.Pool) -> dict | None:
    """Return the most recent pipeline run metadata."""
    async with pool.acquire() as conn:
        row = await conn.fetchrow("""
            SELECT run_id, run_timestamp, driver_count,
                   forecast_window_start, forecast_window_end
            FROM fact_pipeline_runs
            ORDER BY run_timestamp DESC
            LIMIT 1
        """)
    return dict(row) if row else None


async def get_forecast_dates(pool: asyncpg.Pool) -> list[str]:
    """Return ISO dates in the latest pipeline forecast window."""
    run = await get_last_pipeline_run(pool)
    if not run:
        return []

    start = run.get("forecast_window_start")
    end = run.get("forecast_window_end")
    if not start or not end:
        return []

    if isinstance(start, str):
        start = dt.date.fromisoformat(start)
    if isinstance(end, str):
        end = dt.date.fromisoformat(end)

    dates: list[str] = []
    current = start
    while current <= end:
        dates.append(current.isoformat())
        current += dt.timedelta(days=1)
    return dates


async def record_connection_event(
    pool: asyncpg.Pool,
    provider_id: int,
    connection_date: str,
    hour_of_day: int,
    connected: bool,
    source: str = "realtime_push",
) -> None:
    """Record a real-time driver connection event."""
    async with pool.acquire() as conn:
        await conn.execute("""
            INSERT INTO driver_connections
                (provider_id, connection_date, hour_of_day, connected, source)
            VALUES ($1, $2, $3, $4, $5)
            ON CONFLICT (connection_date, provider_id, hour_of_day, source)
            DO UPDATE SET connected = EXCLUDED.connected, recorded_at = NOW()
        """, provider_id, _as_date(connection_date), hour_of_day, connected, source)


async def get_connection_history(
    pool: asyncpg.Pool,
    provider_id: int,
    date_from: dt.date,
    date_to: dt.date,
) -> list[dict[str, Any]]:
    """
    Connection actuals for a driver, bucketed by America/Caracas local date/hour.

    Uses connection_date + hour_of_day (the bucket columns written by the tracker),
    not recorded_at, so hourly snapshots and batched flushes land in the correct hour.
    """
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT
                to_char(connection_date, 'YYYY-MM-DD') AS connection_date,
                hour_of_day,
                connected,
                source,
                recorded_at
            FROM driver_connections
            WHERE provider_id = $1
              AND connection_date >= $2
              AND connection_date <= $3
            ORDER BY connection_date, hour_of_day, recorded_at
            """,
            provider_id,
            date_from,
            date_to,
        )
    return [dict(r) for r in rows]


async def persist_inferred_connections(
    pool: asyncpg.Pool,
    connection_date: dt.date,
    current_hour: int,
    is_today: bool,
) -> int:
    """
    Persist continuity-inferred rows for all drivers on a date (source=inferred).

    Mirrors tracker batch_writer.persist_inferred_connections for backend jobs.
    """
    from domain.services.connection_history import compute_inferred_rows_for_driver

    async with pool.acquire() as conn:
        all_rows = await conn.fetch(
            """
            SELECT provider_id, hour_of_day, connected, source, recorded_at
            FROM driver_connections
            WHERE connection_date = $1
            ORDER BY provider_id, hour_of_day
            """,
            connection_date,
        )
        live_rows = await conn.fetch(
            """
            SELECT provider_id, is_active
            FROM driver_location_current
            """
        )

    live_map = {
        int(r["provider_id"]): (
            bool(r["is_active"] == 1) if r["is_active"] is not None else None
        )
        for r in live_rows
    }

    by_provider: dict[int, list[dict[str, Any]]] = {}
    for row in all_rows:
        record = dict(row)
        by_provider.setdefault(int(record["provider_id"]), []).append(record)

    to_insert: list[dict[str, Any]] = []
    for provider_id, driver_rows in by_provider.items():
        to_insert.extend(
            compute_inferred_rows_for_driver(
                driver_rows,
                provider_id=provider_id,
                target_date=connection_date,
                is_today=is_today,
                current_hour=current_hour,
                live_connected=live_map.get(provider_id),
            )
        )

    if not to_insert:
        return 0

    async with pool.acquire() as conn:
        await conn.executemany(
            """
            INSERT INTO driver_connections
                (provider_id, connection_date, hour_of_day, connected, source)
            VALUES ($1, $2, $3, $4, 'inferred')
            ON CONFLICT (connection_date, provider_id, hour_of_day, source)
            DO UPDATE SET
                connected   = EXCLUDED.connected,
                recorded_at = NOW()
            """,
            [
                (
                    r["provider_id"],
                    r["connection_date"],
                    r["hour_of_day"],
                    r["connected"],
                )
                for r in to_insert
            ],
        )
    return len(to_insert)


async def get_hourly_connection_actuals(
    pool: asyncpg.Pool,
    target_date: dt.date,
) -> list[dict[str, Any]]:
    """
    Per-hour connected driver counts and provider_ids from tracker data.

    Deduplicates multiple sources per (provider, hour): change_stream >
    bootstrap_snapshot > others (latest recorded_at). For today's current
    Caracas hour, merges drivers with is_active=1 from driver_location_current.
    """
    from infrastructure.config.timezone import CARACAS_TZ

    async with pool.acquire() as conn:
        rows = await conn.fetch(
            f"""
            WITH buckets AS (
                SELECT
                    provider_id,
                    hour_of_day,
                    connected,
                    source,
                    recorded_at,
                    CASE source
                        WHEN 'redshift' THEN 1
                        WHEN 'change_stream' THEN 2
                        WHEN 'hourly_snapshot' THEN 3
                        WHEN 'reconciliation' THEN 4
                        WHEN 'bootstrap_snapshot' THEN 5
                        ELSE 6
                    END AS source_rank
                FROM driver_connections
                WHERE connection_date = $1
            ),
            best AS (
                SELECT DISTINCT provider_id, hour_of_day
                FROM buckets
                WHERE connected = TRUE
            ),
            ever_connected AS (
                SELECT DISTINCT provider_id, hour_of_day
                FROM buckets
                WHERE connected = TRUE
            )
            SELECT
                h.hour_of_day,
                COALESCE(
                    array_agg(bc.provider_id ORDER BY bc.provider_id)
                        FILTER (WHERE bc.provider_id IS NOT NULL),
                    '{{}}'
                ) AS provider_ids,
                COALESCE(
                    array_agg(ec.provider_id ORDER BY ec.provider_id)
                        FILTER (WHERE ec.provider_id IS NOT NULL),
                    '{{}}'
                ) AS was_connected_provider_ids
            FROM (
                SELECT DISTINCT hour_of_day FROM buckets
                UNION
                SELECT generate_series(0, 23)::int
            ) h(hour_of_day)
            LEFT JOIN best bc ON bc.hour_of_day = h.hour_of_day
            LEFT JOIN ever_connected ec ON ec.hour_of_day = h.hour_of_day
            GROUP BY h.hour_of_day
            ORDER BY h.hour_of_day
            """,
            target_date,
        )

        by_hour: dict[int, set[int]] = {h: set() for h in range(24)}
        by_hour_was: dict[int, set[int]] = {h: set() for h in range(24)}
        for row in rows:
            hour = int(row["hour_of_day"])
            by_hour[hour] = set(row["provider_ids"] or [])
            by_hour_was[hour] = set(row["was_connected_provider_ids"] or [])

        today_caracas = dt.datetime.now(tz=CARACAS_TZ).date()
        if target_date == today_caracas:
            current_hour = dt.datetime.now(tz=CARACAS_TZ).hour
            live_rows = await conn.fetch(
                """
                SELECT provider_id
                FROM driver_location_current
                WHERE is_active = 1
                """
            )
            for row in live_rows:
                pid = int(row["provider_id"])
                by_hour[current_hour].add(pid)
                by_hour_was[current_hour].add(pid)

    return [
        {
            "hour": hour,
            "connected_count": len(ids),
            "provider_ids": sorted(ids),
            "was_connected_provider_ids": sorted(by_hour_was[hour]),
        }
        for hour, ids in sorted(by_hour.items())
    ]


async def get_driver_live_connected(
    pool: asyncpg.Pool,
    provider_id: int,
) -> bool | None:
    """Return whether the driver is currently active in driver_location_current."""
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT is_active
            FROM driver_location_current
            WHERE provider_id = $1
            """,
            provider_id,
        )
    if row is None or row["is_active"] is None:
        return None
    return bool(row["is_active"] == 1)


async def get_live_drivers(pool: asyncpg.Pool) -> list[dict[str, Any]]:
    """
    Lee driver_location_current via vista v_live_drivers.
    Retorna todos los conductores activos (is_active=1, is_approved=1)
    con su posición y estado más reciente.
    """
    query = """
        SELECT
            provider_id,
            mongo_id,
            lat,
            lng,
            is_active,
            is_approved,
            is_available,
            is_trip,
            location_updated_time,
            last_event_at,
            is_stale
        FROM v_live_drivers
        ORDER BY provider_id
    """
    async with pool.acquire() as conn:
        rows = await conn.fetch(query)
    return [dict(r) for r in rows]


async def get_driver_state_history(
    pool: asyncpg.Pool,
    provider_id: int,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """
    Retorna historial de cambios de estado de un conductor.
    """
    query = """
        SELECT
            id,
            changed_at,
            cluster_time,
            field_name,
            new_value,
            operation_type
        FROM driver_state_changes
        WHERE provider_id = $1
        ORDER BY changed_at DESC
        LIMIT $2
    """
    async with pool.acquire() as conn:
        rows = await conn.fetch(query, provider_id, limit)
    return [dict(r) for r in rows]


# ─────────────────────────────────────────────────────────────
#  Sync write methods — used by pipeline runner (psycopg2)
# ─────────────────────────────────────────────────────────────

def upsert_drivers_sync(
    mongo_ids: dict[int, str],
    provider_ids: list[int],
    seen_date: dt.date,
    is_ecr_flags: dict[int, bool] | None = None,
    cities: dict[int, str] | None = None,
) -> int:
    """Upsert driver master rows into dim_drivers with mongo_id from Redshift.

    Creates rows for all provider_ids. Updates mongo_id and city when non-empty
    values are available. City from Redshift is always written (city_source='redshift')
    and takes precedence over any MongoDB-sourced value.
    """
    if not provider_ids:
        return 0

    flags = is_ecr_flags or {}
    city_map = cities or {}
    records = [
        {
            "provider_id": pid,
            "mongo_id": (mongo_ids.get(pid) or "").strip(),
            "is_ecr": flags.get(pid, True),
            "seen_date": seen_date.isoformat(),
            "city": city_map.get(pid, ""),
        }
        for pid in provider_ids
    ]

    conn = psycopg2.connect(_sync_dsn())
    try:
        with conn.cursor() as cur:
            cur.execute("""
                ALTER TABLE dim_drivers
                ADD COLUMN IF NOT EXISTS is_ecr BOOLEAN NOT NULL DEFAULT TRUE
            """)
            cur.execute("""
                ALTER TABLE dim_drivers
                ADD COLUMN IF NOT EXISTS city VARCHAR(64) NOT NULL DEFAULT ''
            """)
            cur.execute("""
                ALTER TABLE dim_drivers
                ADD COLUMN IF NOT EXISTS city_source VARCHAR(16) NOT NULL DEFAULT ''
            """)
            psycopg2.extras.execute_batch(cur, """
                INSERT INTO dim_drivers (provider_id, mongo_id, is_ecr, first_seen_date, last_seen_date, city, city_source)
                VALUES (%(provider_id)s, %(mongo_id)s, %(is_ecr)s, %(seen_date)s, %(seen_date)s, %(city)s,
                        CASE WHEN %(city)s != '' THEN 'redshift' ELSE '' END)
                ON CONFLICT (provider_id) DO UPDATE SET
                    mongo_id = CASE
                        WHEN EXCLUDED.mongo_id != '' THEN EXCLUDED.mongo_id
                        ELSE dim_drivers.mongo_id
                    END,
                    is_ecr         = EXCLUDED.is_ecr,
                    last_seen_date = EXCLUDED.last_seen_date,
                    city           = CASE
                        WHEN EXCLUDED.city != '' THEN EXCLUDED.city
                        ELSE dim_drivers.city
                    END,
                    city_source    = CASE
                        WHEN EXCLUDED.city != '' THEN 'redshift'
                        ELSE dim_drivers.city_source
                    END,
                    updated_at     = NOW()
            """, records, page_size=1000)
            conn.commit()
        return len(records)
    finally:
        conn.close()


def upsert_rain_sensitivity_sync(
    sensitivities: dict[int, dict],
) -> int:
    """Write rain_sensitivity values to dim_drivers.

    Parameters
    ----------
    sensitivities : dict[int, dict]
        provider_id → {sensitivity: float | None, samples: int}

    Returns
    -------
    int
        Number of rows updated.
    """
    if not sensitivities:
        return 0

    records = [
        {
            "provider_id": pid,
            "rain_sensitivity": v.get("sensitivity"),
            "rain_sensitivity_samples": v.get("samples", 0),
        }
        for pid, v in sensitivities.items()
    ]

    conn = psycopg2.connect(_sync_dsn())
    try:
        with conn.cursor() as cur:
            cur.execute("""
                ALTER TABLE dim_drivers
                ADD COLUMN IF NOT EXISTS rain_sensitivity REAL
            """)
            cur.execute("""
                ALTER TABLE dim_drivers
                ADD COLUMN IF NOT EXISTS rain_sensitivity_samples INTEGER NOT NULL DEFAULT 0
            """)
            cur.execute("""
                ALTER TABLE dim_drivers
                ADD COLUMN IF NOT EXISTS rain_sensitivity_updated_at TIMESTAMPTZ
            """)
            psycopg2.extras.execute_batch(cur, """
                UPDATE dim_drivers SET
                    rain_sensitivity         = %(rain_sensitivity)s,
                    rain_sensitivity_samples = %(rain_sensitivity_samples)s,
                    rain_sensitivity_updated_at = NOW(),
                    updated_at               = NOW()
                WHERE provider_id = %(provider_id)s
            """, records, page_size=1000)
            conn.commit()
        return len(records)
    finally:
        conn.close()


def upsert_driver_connections_redshift_sync(records: list[dict]) -> int:
    """Upsert hourly connection actuals from Redshift (source=redshift)."""
    if not records:
        return 0

    conn = psycopg2.connect(_sync_dsn())
    try:
        with conn.cursor() as cur:
            psycopg2.extras.execute_batch(
                cur,
                """
                INSERT INTO driver_connections
                    (provider_id, connection_date, hour_of_day, connected, source)
                VALUES (%(provider_id)s, %(connection_date)s, %(hour_of_day)s,
                        %(connected)s, 'redshift')
                ON CONFLICT (connection_date, provider_id, hour_of_day, source)
                DO UPDATE SET
                    connected   = EXCLUDED.connected,
                    recorded_at = NOW()
                """,
                records,
                page_size=2000,
            )
            conn.commit()
        return len(records)
    finally:
        conn.close()


def fetch_caracas_hourly_rain_sync(
    start: dt.date,
    end: dt.date,
    rain_mm_threshold: float = 0.0,
) -> dict[tuple[dt.date, int], dict]:
    """Return per-hour Caracas citywide rain averages for a date range.

    Joins ``climate_historical`` with ``dim_climate_hexagons`` where
    ``city = 'caracas'``, averages all 42 H3 cells per UTC timestamp, then
    converts to America/Caracas local time so the slots align with the
    Venezuela-local ``hour_*`` columns from Redshift.

    Parameters
    ----------
    start, end : dt.date
        Inclusive Caracas-local date range (the query expands by ±1 day in
        UTC to capture boundary hours after the UTC→Caracas shift).
    rain_mm_threshold : float
        Minimum average rain (mm) for a slot to be classified as rainy.
        Default 0.0 means any non-zero rain counts.

    Returns
    -------
    dict[(local_date, local_hour), dict]
        Keys: (date in America/Caracas, hour 0-23)
        Values: {avg_rain, avg_precipitation, avg_pop, is_rainy}
            avg_rain / avg_precipitation : float | None (mm)
            avg_pop : float | None (0-1 precipitation probability)
            is_rainy : bool (avg_rain > rain_mm_threshold)
    """
    from infrastructure.config.timezone import CARACAS_TZ

    # Widen the UTC window by 1 day on each side to capture Caracas hours
    # that straddle the UTC midnight boundary.
    utc_start = dt.datetime(start.year, start.month, start.day, tzinfo=dt.timezone.utc) - dt.timedelta(days=1)
    utc_end   = dt.datetime(end.year, end.month, end.day, 23, 59, 59, tzinfo=dt.timezone.utc) + dt.timedelta(days=1)

    sql = """
        SELECT
            ch.observed_at_utc,
            AVG(ch.rain)                        AS avg_rain,
            AVG(ch.precipitation)               AS avg_precipitation,
            AVG(ch.precipitation_probability)   AS avg_pop
        FROM climate_historical ch
        JOIN dim_climate_hexagons hex ON hex.h3_index = ch.h3_index
        WHERE hex.city = 'caracas'
          AND ch.observed_at_utc >= %s
          AND ch.observed_at_utc <= %s
        GROUP BY ch.observed_at_utc
        ORDER BY ch.observed_at_utc
    """

    conn = psycopg2.connect(_sync_dsn())
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(sql, (utc_start, utc_end))
            rows = cur.fetchall()
    finally:
        conn.close()

    result: dict[tuple[dt.date, int], dict] = {}
    for row in rows:
        utc_ts = row["observed_at_utc"]
        if utc_ts.tzinfo is None:
            utc_ts = utc_ts.replace(tzinfo=dt.timezone.utc)
        local_ts  = utc_ts.astimezone(CARACAS_TZ)
        local_date = local_ts.date()
        local_hour = local_ts.hour

        if not (start <= local_date <= end):
            continue

        avg_rain  = float(row["avg_rain"])  if row["avg_rain"]  is not None else None
        avg_prec  = float(row["avg_precipitation"]) if row["avg_precipitation"] is not None else None
        avg_pop   = float(row["avg_pop"])   if row["avg_pop"]   is not None else None
        is_rainy  = (avg_rain is not None and avg_rain > rain_mm_threshold)

        result[(local_date, local_hour)] = {
            "avg_rain":          avg_rain,
            "avg_precipitation": avg_prec,
            "avg_pop":           avg_pop,
            "is_rainy":          is_rainy,
        }

    return result


def recompute_rain_adjusted_sync(
    min_mm: float = 0.2,
    full_mm: float = 2.5,
) -> int:
    """Recompute probability_rain_adjusted from climate_forecast + rain_sensitivity.

    Citywide hourly rain (mm) is averaged across Caracas H3 cells, mapped to
    Caracas local (date, hour), then folded into predictions via a linear ramp:

        intensity = clamp01((avg_mm - min_mm) / (full_mm - min_mm))
        probability_rain_adjusted = clamp01(
            probability_connected + rain_sensitivity * intensity
        )

    High precipitation probability with 0 mm (cloudy only) yields intensity 0.
    Drivers without rain_sensitivity get probability_rain_adjusted =
    probability_connected.

    Returns the number of rows updated.
    """
    if full_mm <= min_mm:
        raise ValueError(f"full_mm ({full_mm}) must be greater than min_mm ({min_mm})")

    conn = psycopg2.connect(_sync_dsn())
    try:
        with conn.cursor() as cur:
            cur.execute("""
                ALTER TABLE predictions_current
                ADD COLUMN IF NOT EXISTS probability_rain_adjusted REAL
            """)
            cur.execute(
                f"""
                WITH hour_rain AS (
                    SELECT
                        (cf.observed_at_utc AT TIME ZONE '{CARACAS_TZ_NAME}')::date
                            AS local_date,
                        EXTRACT(HOUR FROM cf.observed_at_utc
                            AT TIME ZONE '{CARACAS_TZ_NAME}')::int AS local_hour,
                        AVG(cf.rain) AS avg_mm
                    FROM climate_forecast cf
                    JOIN dim_climate_hexagons hex ON hex.h3_index = cf.h3_index
                    WHERE hex.city = 'caracas'
                    GROUP BY local_date, local_hour
                ),
                joined AS (
                    SELECT
                        pc.provider_id,
                        pc.forecast_date,
                        pc.hour_of_day,
                        pc.probability_connected,
                        d.city,
                        d.rain_sensitivity,
                        hr.avg_mm
                    FROM predictions_current pc
                    JOIN dim_drivers d ON d.provider_id = pc.provider_id
                    LEFT JOIN hour_rain hr
                        ON hr.local_date = pc.forecast_date
                       AND hr.local_hour = pc.hour_of_day
                )
                UPDATE predictions_current pc
                SET probability_rain_adjusted = CASE
                    WHEN j.city = 'caracas'
                         AND j.rain_sensitivity IS NOT NULL
                         AND j.avg_mm IS NOT NULL
                    THEN LEAST(1.0, GREATEST(0.0,
                        j.probability_connected + j.rain_sensitivity * GREATEST(
                            0.0,
                            LEAST(1.0, (j.avg_mm - %s) / (%s - %s))
                        )
                    ))
                    ELSE j.probability_connected
                END
                FROM joined j
                WHERE pc.provider_id = j.provider_id
                  AND pc.forecast_date = j.forecast_date
                  AND pc.hour_of_day = j.hour_of_day
                """,
                (min_mm, full_mm, min_mm),
            )
            updated = cur.rowcount
            conn.commit()
        return updated
    finally:
        conn.close()


def recompute_live_adjusted_sync() -> int:
    """Recompute probability_live_adjusted for today's forecast using live tracker data.

    Stacks on top of rain-adjusted probability when available:
        base = COALESCE(probability_rain_adjusted, probability_connected)

    Only updates rows where forecast_date = today (Caracas). Clears live_adjusted
    for other dates. Refreshes mv_fleet_summary when done.

    Returns the number of rows updated for today.
    """
    import datetime as dt
    from zoneinfo import ZoneInfo

    from domain.services.live_connection_adjustment import (
        DriverTodayProfile,
        LiveAdjustmentParams,
        LiveDriverState,
        adjust_hour_probability,
        compute_hours_connected_today,
    )
    from infrastructure.config.pipeline_params import DEFAULT_PARAMS

    params_cfg = DEFAULT_PARAMS
    adj_params = LiveAdjustmentParams(
        peak_hour_threshold=params_cfg.live_peak_hour_threshold,
        connected_now_blend=params_cfg.live_connected_now_blend,
        momentum_weight=params_cfg.live_momentum_weight,
        fatigue_penalty_max=params_cfg.live_fatigue_penalty_max,
        partial_shift_decay=params_cfg.live_partial_shift_decay,
        late_start_penalty=params_cfg.live_late_start_penalty,
    )

    now_caracas = dt.datetime.now(ZoneInfo(CARACAS_TZ_NAME))
    today = now_caracas.date()
    current_hour = now_caracas.hour
    minute_of_hour = now_caracas.minute

    conn = psycopg2.connect(_sync_dsn())
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("""
                ALTER TABLE predictions_current
                ADD COLUMN IF NOT EXISTS probability_live_adjusted REAL
            """)
            cur.execute("""
                ALTER TABLE predictions_current
                ADD COLUMN IF NOT EXISTS live_adjusted_at TIMESTAMPTZ
            """)

            cur.execute("""
                UPDATE predictions_current
                SET probability_live_adjusted = NULL,
                    live_adjusted_at = NULL
                WHERE forecast_date != %s
            """, (today,))

            cur.execute("""
                SELECT
                    provider_id,
                    hour_of_day,
                    COALESCE(probability_rain_adjusted, probability_connected) AS base_prob
                FROM predictions_current
                WHERE forecast_date = %s
                ORDER BY provider_id, hour_of_day
            """, (today,))
            pred_rows = cur.fetchall()

            if not pred_rows:
                conn.commit()
                return 0

            cur.execute("""
                SELECT provider_id, hour_of_day
                FROM driver_connections
                WHERE connection_date = %s
                  AND connected = TRUE
            """, (today,))
            conn_rows = cur.fetchall()

            cur.execute("""
                SELECT provider_id, is_active
                FROM driver_location_current
            """)
            live_rows = cur.fetchall()

        connected_hours_by_driver: dict[int, set[int]] = {}
        for row in conn_rows:
            pid = int(row["provider_id"])
            connected_hours_by_driver.setdefault(pid, set()).add(int(row["hour_of_day"]))

        live_map: dict[int, bool] = {}
        for row in live_rows:
            pid = int(row["provider_id"])
            live_map[pid] = bool(row.get("is_active") == 1)

        hour_probs_by_driver: dict[int, dict[int, float]] = {}
        base_by_key: dict[tuple[int, int], float] = {}
        for row in pred_rows:
            pid = int(row["provider_id"])
            hour = int(row["hour_of_day"])
            base = float(row["base_prob"])
            hour_probs_by_driver.setdefault(pid, {})[hour] = base
            base_by_key[(pid, hour)] = base

        updates: list[tuple[float, int, int, dt.date]] = []
        for pid, hour_probs in hour_probs_by_driver.items():
            is_connected = live_map.get(pid, False)
            hours_connected = compute_hours_connected_today(
                connected_hours_by_driver.get(pid, set()),
                is_connected_now=is_connected,
                current_hour=current_hour,
            )
            state = LiveDriverState(
                provider_id=pid,
                is_connected_now=is_connected,
                hours_connected_today=hours_connected,
                current_hour=current_hour,
                minute_of_hour=minute_of_hour,
            )
            profile = DriverTodayProfile(hour_probs=hour_probs)
            for hour in range(24):
                base = base_by_key.get((pid, hour), hour_probs.get(hour, 0.0))
                adjusted = adjust_hour_probability(base, hour, state, profile, adj_params)
                updates.append((adjusted, pid, today, hour))

        with conn.cursor() as cur:
            psycopg2.extras.execute_batch(
                cur,
                """
                UPDATE predictions_current
                SET probability_live_adjusted = %s,
                    live_adjusted_at = NOW()
                WHERE provider_id = %s
                  AND forecast_date = %s
                  AND hour_of_day = %s
                """,
                updates,
                page_size=2000,
            )
            gated = _apply_car_rental_gate(cur)
            if gated:
                logger.info("car_rental gate: zeroed %d prediction rows", gated)
            cur.execute("REFRESH MATERIALIZED VIEW CONCURRENTLY mv_fleet_summary")
            conn.commit()

        return len(updates)
    finally:
        conn.close()


async def get_climate_forecast_summary(
    pool: asyncpg.Pool,
    target_date: str,
) -> list[dict[str, Any]]:
    """Citywide per-hour rain stats for a Caracas calendar date."""
    forecast_date_val = _as_date(target_date)
    query = f"""
        WITH cell_hour AS (
            SELECT
                EXTRACT(HOUR FROM cf.observed_at_utc
                    AT TIME ZONE '{CARACAS_TZ_NAME}')::int AS hour,
                cf.precipitation_probability,
                cf.rain
            FROM climate_forecast cf
            JOIN dim_climate_hexagons hex ON hex.h3_index = cf.h3_index
            WHERE hex.city = 'caracas'
              AND (cf.observed_at_utc AT TIME ZONE '{CARACAS_TZ_NAME}')::date = $1
        )
        SELECT
            hour,
            ROUND(AVG(precipitation_probability)::numeric, 4) AS avg_rain_probability,
            ROUND(MAX(precipitation_probability)::numeric, 4) AS max_rain_probability,
            ROUND(AVG(rain)::numeric, 4) AS avg_rain_mm
        FROM cell_hour
        GROUP BY hour
        ORDER BY hour
    """
    async with pool.acquire() as conn:
        rows = await conn.fetch(query, forecast_date_val)
    return [dict(r) for r in rows]


async def get_climate_forecast_hexagons(
    pool: asyncpg.Pool,
    target_date: str,
    hour: int,
) -> list[dict[str, Any]]:
    """Per-hexagon rain data for one Caracas local hour."""
    forecast_date_val = _as_date(target_date)
    query = f"""
        SELECT
            hex.h3_index,
            hex.latitude_api  AS lat,
            hex.longitude_api AS lng,
            cf.precipitation_probability AS rain_probability,
            cf.rain AS rain_mm
        FROM climate_forecast cf
        JOIN dim_climate_hexagons hex ON hex.h3_index = cf.h3_index
        WHERE hex.city = 'caracas'
          AND (cf.observed_at_utc AT TIME ZONE '{CARACAS_TZ_NAME}')::date = $1
          AND EXTRACT(HOUR FROM cf.observed_at_utc
              AT TIME ZONE '{CARACAS_TZ_NAME}')::int = $2
        ORDER BY hex.point_index
    """
    async with pool.acquire() as conn:
        rows = await conn.fetch(query, forecast_date_val, hour)
    return [dict(r) for r in rows]


async def get_climate_forecast_dates(pool: asyncpg.Pool) -> list[str]:
    """Distinct future Caracas dates available in climate_forecast."""
    query = f"""
        SELECT DISTINCT
            (cf.observed_at_utc AT TIME ZONE '{CARACAS_TZ_NAME}')::date AS local_date
        FROM climate_forecast cf
        JOIN dim_climate_hexagons hex ON hex.h3_index = cf.h3_index
        WHERE hex.city = 'caracas'
          AND (cf.observed_at_utc AT TIME ZONE '{CARACAS_TZ_NAME}') >=
              date_trunc('hour', NOW() AT TIME ZONE '{CARACAS_TZ_NAME}')
        ORDER BY local_date
    """
    async with pool.acquire() as conn:
        rows = await conn.fetch(query)
    return [str(r["local_date"]) for r in rows]


def fetch_dim_driver_ids_sync() -> list[int]:
    """Return all provider_ids from dim_drivers."""
    conn = psycopg2.connect(_sync_dsn())
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT provider_id FROM dim_drivers ORDER BY provider_id")
            return [int(row[0]) for row in cur.fetchall()]
    finally:
        conn.close()


def upsert_predictions_sync(run_id: str, rows: list[dict], run_date: dt.date) -> tuple[int, int]:
    """
    Write prediction rows to both predictions_current (UPSERT) and
    predictions_history (INSERT). Returns (current_count, history_count).
    Uses psycopg2 for compatibility with the synchronous pipeline runner.
    """
    conn = psycopg2.connect(_sync_dsn())
    try:
        current_records = [{
            "provider_id": int(r["provider_id"]),
            "forecast_date": r["forecast_date"],
            "hour_of_day": int(r["hour_of_day"]),
            "run_id": run_id,
            "probability_base": float(r.get("probability_base") or r.get("probability_connected") or 0),
            "probability_connected": float(r.get("probability_connected") or 0),
            "activity_state": r.get("activity_state", "active"),
            "activity_confidence": float(r.get("activity_confidence") or 1.0),
            "days_active_14d": int(r.get("days_active_14d") or 0),
            "driver_tenure_days": int(r.get("driver_tenure_days") or 0),
            "context_bucket": r.get("context_bucket", "normal"),
            "used_bucket": r.get("used_bucket", "normal"),
        } for r in rows]

        with conn.cursor() as cur:
            cur.execute("""
                ALTER TABLE predictions_current
                ADD COLUMN IF NOT EXISTS probability_rain_adjusted REAL
            """)
            cur.execute("""
                ALTER TABLE predictions_history
                ADD COLUMN IF NOT EXISTS probability_rain_adjusted REAL
            """)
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
            """, current_records, page_size=2000)

            # Preserve rain-adjusted values when pipeline re-runs
            cur.execute("""
                UPDATE predictions_current pc
                SET probability_rain_adjusted = pc.probability_connected
                WHERE probability_rain_adjusted IS NULL
            """)
            cur.execute("""
                UPDATE predictions_current
                SET probability_live_adjusted = NULL,
                    live_adjusted_at = NULL
            """)

            history_records = [{**r, "run_date": run_date.isoformat()} for r in current_records]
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
            """, history_records, page_size=2000)

            # Refresh materialized view
            cur.execute("REFRESH MATERIALIZED VIEW CONCURRENTLY mv_fleet_summary")
            conn.commit()

        return len(current_records), len(history_records)
    finally:
        conn.close()


def save_pipeline_run_sync(run_meta: dict) -> str:
    """Save pipeline run metadata to fact_pipeline_runs."""
    conn = psycopg2.connect(_sync_dsn())
    try:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO fact_pipeline_runs
                    (run_id, hist_start, hist_end, recent_start, recent_end,
                     recency_weight, driver_count, forecast_window_start, forecast_window_end)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (run_id) DO NOTHING
            """, (
                run_meta.get("run_date", dt.datetime.now().isoformat(timespec="seconds")),
                run_meta.get("hist_start"),
                run_meta.get("hist_end"),
                run_meta.get("recent_start"),
                run_meta.get("recent_end"),
                run_meta.get("recency_weight"),
                run_meta.get("driver_count"),
                run_meta.get("forecast_window_start"),
                run_meta.get("forecast_window_end"),
            ))
            conn.commit()
        return run_meta.get("run_date", "")
    finally:
        conn.close()
