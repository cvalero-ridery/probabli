"""
batch_writer.py — PostgreSQL batch writer for live tracking data.

Three write operations:
1. upsert_locations()  — UPSERT to driver_location_current (batch, every 30s)
2. insert_connections() — INSERT to driver_connections (batch, every 5 min)
3. insert_state_changes() — INSERT to driver_state_changes (immediate)

All use psycopg2 (sync) because the tracker is a standalone process,
not a FastAPI app. execute_batch() for high-throughput inserts.
"""

import json
import logging
from datetime import date, timezone

from src.config.timezone import CARACAS_TZ
from typing import List

import psycopg2
import psycopg2.extras

from src.domain.entities.driver_event import DriverEvent
from src.domain.is_trip import normalize_is_trip

logger = logging.getLogger(__name__)

# State fields that get their own row in driver_state_changes
STATE_FIELDS = {"is_active", "is_approved", "is_available"}


def _is_trip_dumps(obj) -> str:
    """JSON-encode is_trip, coercing non-serializable values (e.g. ObjectId) to str."""
    return json.dumps(obj, default=str)


def _is_trip_param(value):
    normalized = normalize_is_trip(value)
    if normalized is None:
        return None
    return psycopg2.extras.Json(normalized, dumps=_is_trip_dumps)


class PostgreSQLBatchWriter:
    """
    Writes driver events to PostgreSQL using psycopg2.

    A new connection is opened for each batch write and closed immediately
    after. This is intentional: the tracker runs infrequently enough that
    connection overhead is negligible, and it avoids holding idle connections
    during the long intervals between flushes.

    For higher throughput, swap this for a persistent connection with
    autocommit=True — but that's only needed at >1000 rows/s sustained.
    """

    def __init__(self, database_url: str) -> None:
        self._dsn = database_url

    def _connect(self):
        return psycopg2.connect(self._dsn)

    def fetch_location_current(self) -> dict[int, dict]:
        """Return driver_location_current rows keyed by provider_id."""
        conn = self._connect()
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(
                    """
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
                        last_event_at
                    FROM driver_location_current
                    """
                )
                rows = cur.fetchall()
            return {int(row["provider_id"]): dict(row) for row in rows}
        finally:
            conn.close()

    def upsert_locations(self, events: List[DriverEvent]) -> int:
        """
        UPSERT latest driver position and state to driver_location_current.

        Each call receives the deduplicated latest-per-driver list from
        EventBuffer, so N = number of unique active drivers.
        """
        if not events:
            return 0

        records = []
        for e in events:
            if not e.has_location:
                continue
            records.append({
                "provider_id": e.provider_id,
                "mongo_id": e.mongo_id,
                "lat": e.lat,
                "lng": e.lng,
                "is_active": e.is_active,
                "is_approved": e.is_approved,
                "is_available": e.is_available,
                "is_trip": _is_trip_param(e.is_trip),
                "location_updated_time": e.location_updated_time,
                "last_event_at": e.event_captured_at,
            })

        if not records:
            return 0

        conn = self._connect()
        try:
            with conn.cursor() as cur:
                psycopg2.extras.execute_batch(cur, """
                    INSERT INTO driver_location_current
                        (provider_id, mongo_id, lat, lng,
                         is_active, is_approved, is_available, is_trip,
                         location_updated_time, last_event_at, updated_at)
                    VALUES
                        (%(provider_id)s, %(mongo_id)s, %(lat)s, %(lng)s,
                         %(is_active)s, %(is_approved)s, %(is_available)s, %(is_trip)s,
                         %(location_updated_time)s, %(last_event_at)s, NOW())
                    ON CONFLICT (provider_id) DO UPDATE SET
                        mongo_id              = EXCLUDED.mongo_id,
                        lat                   = EXCLUDED.lat,
                        lng                   = EXCLUDED.lng,
                        is_active             = COALESCE(EXCLUDED.is_active, driver_location_current.is_active),
                        is_approved           = COALESCE(EXCLUDED.is_approved, driver_location_current.is_approved),
                        is_available          = COALESCE(EXCLUDED.is_available, driver_location_current.is_available),
                        is_trip               = COALESCE(EXCLUDED.is_trip, driver_location_current.is_trip),
                        location_updated_time = COALESCE(EXCLUDED.location_updated_time, driver_location_current.location_updated_time),
                        last_event_at         = EXCLUDED.last_event_at,
                        updated_at            = NOW()
                    WHERE EXCLUDED.last_event_at > driver_location_current.last_event_at
                """, records, page_size=500)
                conn.commit()
            logger.debug("upsert_locations: %d rows", len(records))
            return len(records)
        finally:
            conn.close()

    def insert_connections(self, events: List[DriverEvent]) -> int:
        """
        INSERT all events into driver_connections (hourly connection data).

        Maps each event to its (date, hour_of_day) bucket. Uses ON CONFLICT
        DO NOTHING to handle duplicate events on tracker restart.
        """
        if not events:
            return 0

        records = []
        for e in events:
            ts = e.cluster_time or e.event_captured_at
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            ts_local = ts.astimezone(CARACAS_TZ)
            records.append({
                "provider_id": e.provider_id,
                "connection_date": ts_local.date(),
                "hour_of_day": ts_local.hour,
                "connected": bool(e.is_active == 1) if e.is_active is not None else True,
                "source": "change_stream",
            })

        conn = self._connect()
        try:
            with conn.cursor() as cur:
                psycopg2.extras.execute_batch(cur, """
                    INSERT INTO driver_connections
                        (provider_id, connection_date, hour_of_day, connected, source)
                    VALUES
                        (%(provider_id)s, %(connection_date)s, %(hour_of_day)s, %(connected)s, %(source)s)
                    ON CONFLICT (connection_date, provider_id, hour_of_day, source) DO NOTHING
                """, records, page_size=2000)
                conn.commit()
            logger.debug("insert_connections: %d rows", len(records))
            return len(records)
        finally:
            conn.close()

    def upsert_locations_snapshot(self, events: List[DriverEvent]) -> int:
        """
        UPSERT driver state at startup — includes drivers without GPS fix.
        Always overwrites (no last_event_at guard) so a quiet fleet still syncs.

        Also backfills dim_drivers.city from MongoDB for drivers that have no
        city set yet (Redshift city always takes precedence; only fills gaps).
        """
        if not events:
            return 0

        records = []
        city_records = []
        for e in events:
            records.append({
                "provider_id": e.provider_id,
                "mongo_id": e.mongo_id,
                "lat": e.lat,
                "lng": e.lng,
                "is_active": e.is_active,
                "is_approved": e.is_approved,
                "is_available": e.is_available,
                "is_trip": _is_trip_param(e.is_trip),
                "location_updated_time": e.location_updated_time,
                "last_event_at": e.event_captured_at,
            })
            if e.city:
                city_records.append({
                    "provider_id": e.provider_id,
                    "city": e.city,
                })

        conn = self._connect()
        try:
            with conn.cursor() as cur:
                psycopg2.extras.execute_batch(cur, """
                    INSERT INTO driver_location_current
                        (provider_id, mongo_id, lat, lng,
                         is_active, is_approved, is_available, is_trip,
                         location_updated_time, last_event_at, updated_at)
                    VALUES
                        (%(provider_id)s, %(mongo_id)s, %(lat)s, %(lng)s,
                         %(is_active)s, %(is_approved)s, %(is_available)s, %(is_trip)s,
                         %(location_updated_time)s, %(last_event_at)s, NOW())
                    ON CONFLICT (provider_id) DO UPDATE SET
                        mongo_id              = EXCLUDED.mongo_id,
                        lat                   = COALESCE(EXCLUDED.lat, driver_location_current.lat),
                        lng                   = COALESCE(EXCLUDED.lng, driver_location_current.lng),
                        is_active             = COALESCE(EXCLUDED.is_active, driver_location_current.is_active),
                        is_approved           = COALESCE(EXCLUDED.is_approved, driver_location_current.is_approved),
                        is_available          = COALESCE(EXCLUDED.is_available, driver_location_current.is_available),
                        is_trip               = COALESCE(EXCLUDED.is_trip, driver_location_current.is_trip),
                        location_updated_time = COALESCE(EXCLUDED.location_updated_time, driver_location_current.location_updated_time),
                        last_event_at         = EXCLUDED.last_event_at,
                        updated_at            = NOW()
                """, records, page_size=500)

                # Backfill city on dim_drivers only when city_source is not
                # 'redshift' (Redshift always wins; this fills gaps from MongoDB).
                if city_records:
                    psycopg2.extras.execute_batch(cur, """
                        UPDATE dim_drivers
                        SET    city        = %(city)s,
                               city_source = 'mongo',
                               updated_at  = NOW()
                        WHERE  provider_id = %(provider_id)s
                          AND  city_source != 'redshift'
                          AND  (city IS NULL OR city = '')
                    """, city_records, page_size=500)

                conn.commit()
            logger.info("upsert_locations_snapshot: %d rows", len(records))
            return len(records)
        finally:
            conn.close()

    def insert_hourly_connection_snapshot(
        self, connection_date: date, hour_of_day: int
    ) -> int:
        """
        Snapshot fleet connection state for a completed Caracas hour.

        Reads every row in driver_location_current and writes connected/disconnected
        records with source=hourly_snapshot. Runs at each hour boundary.
        """
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO driver_connections
                        (provider_id, connection_date, hour_of_day, connected, source)
                    SELECT
                        provider_id,
                        %s,
                        %s,
                        (is_active = 1),
                        'hourly_snapshot'
                    FROM driver_location_current
                    ON CONFLICT (connection_date, provider_id, hour_of_day, source)
                    DO UPDATE SET
                        connected   = EXCLUDED.connected,
                        recorded_at = NOW()
                    """,
                    (connection_date, hour_of_day),
                )
                n = cur.rowcount
                conn.commit()
            logger.info(
                "insert_hourly_connection_snapshot: %d rows for %s hour %02d",
                n,
                connection_date,
                hour_of_day,
            )
            return n
        finally:
            conn.close()

    def persist_inferred_connections(
        self, connection_date: date, current_hour: int, is_today: bool
    ) -> int:
        """
        Persist continuity-inferred rows to driver_connections (source=inferred).

        Scans all drivers with data on connection_date, fills gaps where adjacent
        hours show uninterrupted connection/disconnection. Used by prediction models.
        """
        from src.domain.connection_history import compute_inferred_rows_for_driver

        conn = self._connect()
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(
                    """
                    SELECT provider_id, hour_of_day, connected, source, recorded_at
                    FROM driver_connections
                    WHERE connection_date = %s
                    ORDER BY provider_id, hour_of_day
                    """,
                    (connection_date,),
                )
                all_rows = [dict(r) for r in cur.fetchall()]

                cur.execute(
                    """
                    SELECT provider_id, is_active
                    FROM driver_location_current
                    """
                )
                live_map = {
                    int(r["provider_id"]): (
                        bool(r["is_active"] == 1) if r["is_active"] is not None else None
                    )
                    for r in cur.fetchall()
                }

            by_provider: dict[int, list[dict]] = {}
            for row in all_rows:
                by_provider.setdefault(int(row["provider_id"]), []).append(row)

            to_insert: list[dict] = []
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

            with conn.cursor() as cur:
                psycopg2.extras.execute_batch(
                    cur,
                    """
                    INSERT INTO driver_connections
                        (provider_id, connection_date, hour_of_day, connected, source)
                    VALUES
                        (%(provider_id)s, %(connection_date)s, %(hour_of_day)s,
                         %(connected)s, 'inferred')
                    ON CONFLICT (connection_date, provider_id, hour_of_day, source)
                    DO UPDATE SET
                        connected   = EXCLUDED.connected,
                        recorded_at = NOW()
                    """,
                    to_insert,
                    page_size=2000,
                )
                conn.commit()
            logger.info(
                "persist_inferred_connections: %d rows for %s (is_today=%s)",
                len(to_insert),
                connection_date,
                is_today,
            )
            return len(to_insert)
        finally:
            conn.close()

    def upsert_connections_snapshot(
        self, events: List[DriverEvent], *, source: str = "bootstrap_snapshot"
    ) -> int:
        """UPSERT current-hour connection state from a fleet snapshot."""
        if not events:
            return 0

        records = []
        for e in events:
            ts = e.cluster_time or e.event_captured_at
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            ts_local = ts.astimezone(CARACAS_TZ)
            records.append({
                "provider_id": e.provider_id,
                "connection_date": ts_local.date(),
                "hour_of_day": ts_local.hour,
                "connected": bool(e.is_active == 1) if e.is_active is not None else True,
                "source": source,
            })

        conn = self._connect()
        try:
            with conn.cursor() as cur:
                psycopg2.extras.execute_batch(cur, """
                    INSERT INTO driver_connections
                        (provider_id, connection_date, hour_of_day, connected, source)
                    VALUES
                        (%(provider_id)s, %(connection_date)s, %(hour_of_day)s, %(connected)s, %(source)s)
                    ON CONFLICT (connection_date, provider_id, hour_of_day, source)
                    DO UPDATE SET
                        connected   = EXCLUDED.connected,
                        recorded_at = NOW()
                """, records, page_size=2000)
                conn.commit()
            logger.info("upsert_connections_snapshot (%s): %d rows", source, len(records))
            return len(records)
        finally:
            conn.close()

    def insert_state_changes(self, event: DriverEvent) -> None:
        """
        INSERT one row per changed state field to driver_state_changes.

        Called immediately (not batched) because state changes are low-volume
        but high-value for the probability model.
        """
        ts = event.cluster_time or event.event_captured_at

        records = []
        field_map = {
            "is_active": event.is_active,
            "is_approved": event.is_approved,
            "is_available": event.is_available,
        }
        for field_name in event.changed_fields:
            if field_name not in STATE_FIELDS:
                continue
            new_val = field_map.get(field_name)
            records.append({
                "provider_id": event.provider_id,
                "changed_at": ts,
                "cluster_time": event.cluster_time,
                "field_name": field_name,
                "new_value": new_val,
                "operation_type": event.operation_type,
                "resume_token": event.resume_token,
            })

        if not records:
            return

        conn = self._connect()
        try:
            with conn.cursor() as cur:
                psycopg2.extras.execute_batch(cur, """
                    INSERT INTO driver_state_changes
                        (provider_id, changed_at, cluster_time,
                         field_name, new_value, operation_type, resume_token)
                    VALUES
                        (%(provider_id)s, %(changed_at)s, %(cluster_time)s,
                         %(field_name)s, %(new_value)s, %(operation_type)s, %(resume_token)s)
                """, records)
                conn.commit()
            logger.debug("insert_state_changes: %d rows for provider %s", len(records), event.provider_id)
        finally:
            conn.close()

    # ── car_rentals_status ────────────────────────────────────

    def upsert_car_rental(
        self,
        rental_id: str,
        driver_unique_id: int | None,
        status: int | None,
        cluster_time,
    ) -> None:
        """UPSERT one car_rentals document into car_rentals_status."""
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO car_rentals_status
                        (rental_id, driver_unique_id, status, cluster_time, updated_at)
                    VALUES
                        (%s, %s, %s, %s, NOW())
                    ON CONFLICT (rental_id) DO UPDATE SET
                        driver_unique_id = EXCLUDED.driver_unique_id,
                        status           = EXCLUDED.status,
                        cluster_time     = EXCLUDED.cluster_time,
                        updated_at       = NOW()
                    """,
                    (rental_id, driver_unique_id, status, cluster_time),
                )
                conn.commit()
        finally:
            conn.close()

    def upsert_car_rentals_snapshot(self, records: list[dict]) -> int:
        """Batch UPSERT car_rentals bootstrap snapshot."""
        if not records:
            return 0

        conn = self._connect()
        try:
            with conn.cursor() as cur:
                psycopg2.extras.execute_batch(
                    cur,
                    """
                    INSERT INTO car_rentals_status
                        (rental_id, driver_unique_id, status, cluster_time, updated_at)
                    VALUES
                        (%(rental_id)s, %(driver_unique_id)s, %(status)s,
                         %(cluster_time)s, NOW())
                    ON CONFLICT (rental_id) DO UPDATE SET
                        driver_unique_id = EXCLUDED.driver_unique_id,
                        status           = EXCLUDED.status,
                        cluster_time     = COALESCE(
                            EXCLUDED.cluster_time, car_rentals_status.cluster_time
                        ),
                        updated_at       = NOW()
                    """,
                    records,
                    page_size=500,
                )
                conn.commit()
            logger.info("upsert_car_rentals_snapshot: %d rows", len(records))
            return len(records)
        finally:
            conn.close()

    def delete_car_rental(self, rental_id: str) -> None:
        """Remove a car_rentals document from car_rentals_status."""
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM car_rentals_status WHERE rental_id = %s",
                    (rental_id,),
                )
                conn.commit()
        finally:
            conn.close()
