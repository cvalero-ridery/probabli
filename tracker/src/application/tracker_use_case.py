"""
tracker_use_case.py — Application orchestrator for live tracking.

Receives driver events from the Change Stream adapter and:
1. Buffers location events → flushed to driver_location_current every 30s
2. Buffers all events → flushed to driver_connections every 5 min
3. Writes state changes (is_active/is_approved/is_available) immediately

Uses threading.Timer for flush scheduling (same pattern as ridery-apolo's
CSV rotation timer).
"""

import logging
import threading
from datetime import datetime, timedelta
from typing import Optional

from src.application.event_buffer import EventBuffer
from src.application.hourly_snapshot_scheduler import HourlySnapshotScheduler
from src.config.timezone import CARACAS_TZ
from src.domain.entities.driver_event import DriverEvent

logger = logging.getLogger(__name__)


class TrackerUseCase:
    """
    Orchestrates the two-speed write strategy:
    - Fast: location UPSERT every LOCATION_FLUSH_SECONDS (default 30s)
    - Slow: connection INSERT every CONNECTION_FLUSH_SECONDS (default 300s)
    - Immediate: state changes (is_active, is_approved, is_available)

    Parameters
    ----------
    batch_writer:
        PostgreSQLBatchWriter instance for DB writes.
    location_flush_seconds:
        How often to flush positions to driver_location_current.
    connection_flush_seconds:
        How often to flush events to driver_connections.
    """

    def __init__(
        self,
        batch_writer,
        location_flush_seconds: int = 30,
        connection_flush_seconds: int = 300,
    ) -> None:
        self._writer = batch_writer
        self._buffer = EventBuffer()
        self._location_interval = location_flush_seconds
        self._connection_interval = connection_flush_seconds
        self._location_timer: Optional[threading.Timer] = None
        self._connection_timer: Optional[threading.Timer] = None
        self._hourly_scheduler: Optional[HourlySnapshotScheduler] = None
        self._running = False

    def start(self) -> None:
        """Start flush timers."""
        self._running = True
        self._schedule_location_flush()
        self._schedule_connection_flush()
        self._hourly_scheduler = HourlySnapshotScheduler(self._run_hourly_snapshot)
        self._hourly_scheduler.start()
        logger.info(
            "TrackerUseCase started (location every %ds, connections every %ds)",
            self._location_interval,
            self._connection_interval,
        )

    def bootstrap_from_snapshot(self, events: list[DriverEvent]) -> None:
        """Write full fleet state immediately (tracker startup)."""
        if not events:
            logger.warning("Bootstrap snapshot: no events to write")
            return
        try:
            n_loc = self._writer.upsert_locations_snapshot(events)
            n_conn = self._writer.upsert_connections_snapshot(events)
            logger.info(
                "Bootstrap snapshot complete: %d locations, %d connection rows",
                n_loc,
                n_conn,
            )
            now = datetime.now(CARACAS_TZ)
            inferred = self._writer.persist_inferred_connections(
                now.date(),
                current_hour=now.hour,
                is_today=True,
            )
            if inferred:
                logger.info("Bootstrap: persisted %d inferred connection rows", inferred)
        except Exception as exc:
            logger.error("Bootstrap snapshot failed: %s", exc)
            raise

    def handle_event(self, event: DriverEvent) -> None:
        """
        Process one driver event:
        - Always buffer (location + connection)
        - If state fields changed: write immediately to driver_state_changes
        """
        self._buffer.add(event)

        if event.has_state_change:
            self._write_state_changes_immediate(event)

    def shutdown(self) -> None:
        """Cancel timers and flush all pending buffers."""
        self._running = False
        if self._location_timer:
            self._location_timer.cancel()
        if self._connection_timer:
            self._connection_timer.cancel()
        if self._hourly_scheduler:
            self._hourly_scheduler.stop()
        # Final flush
        self._flush_locations()
        self._flush_connections()
        logger.info("TrackerUseCase shutdown complete.")

    # ── Flush methods ─────────────────────────────────────────

    def _flush_locations(self) -> None:
        events = self._buffer.flush_locations()
        if events:
            try:
                n = self._writer.upsert_locations(events)
                logger.info("Location flush: %d drivers upserted to driver_location_current", n)
            except Exception as exc:
                logger.error("Location flush failed: %s", exc)

    def _flush_connections(self) -> None:
        events = self._buffer.flush_connections()
        if events:
            try:
                n = self._writer.insert_connections(events)
                logger.info("Connection flush: %d events inserted to driver_connections", n)
            except Exception as exc:
                logger.error("Connection flush failed: %s", exc)
                return
        self._persist_inferred_today()

    def _persist_inferred_today(self) -> None:
        """Persist inferred gaps for today so models see continuous connection data."""
        now = datetime.now(CARACAS_TZ)
        try:
            n = self._writer.persist_inferred_connections(
                now.date(),
                current_hour=now.hour,
                is_today=True,
            )
            if n:
                logger.info("Persisted %d inferred connection rows for today", n)
        except Exception as exc:
            logger.error("Inferred connection persist failed: %s", exc)

    def _write_state_changes_immediate(self, event: DriverEvent) -> None:
        try:
            self._writer.insert_state_changes(event)
        except Exception as exc:
            logger.error("State change write failed for provider %s: %s", event.provider_id, exc)

    # ── Timer scheduling ──────────────────────────────────────

    def _schedule_location_flush(self) -> None:
        if not self._running:
            return
        self._location_timer = threading.Timer(
            self._location_interval, self._location_flush_and_reschedule
        )
        self._location_timer.daemon = True
        self._location_timer.start()

    def _schedule_connection_flush(self) -> None:
        if not self._running:
            return
        self._connection_timer = threading.Timer(
            self._connection_interval, self._connection_flush_and_reschedule
        )
        self._connection_timer.daemon = True
        self._connection_timer.start()

    def _location_flush_and_reschedule(self) -> None:
        try:
            self._flush_locations()
        except Exception as exc:
            logger.error("Scheduled location flush error: %s", exc)
        finally:
            self._schedule_location_flush()

    def _connection_flush_and_reschedule(self) -> None:
        try:
            self._flush_connections()
        except Exception as exc:
            logger.error("Scheduled connection flush error: %s", exc)
        finally:
            self._schedule_connection_flush()

    def _run_hourly_snapshot(self) -> None:
        """Write fleet state for the Caracas hour that just ended."""
        now = datetime.now(CARACAS_TZ)
        if now.hour == 0:
            snapshot_date = (now - timedelta(days=1)).date()
            snapshot_hour = 23
        else:
            snapshot_date = now.date()
            snapshot_hour = now.hour - 1
        try:
            n = self._writer.insert_hourly_connection_snapshot(snapshot_date, snapshot_hour)
            logger.info(
                "Hourly connection snapshot: %d drivers for %s H%02d",
                n,
                snapshot_date,
                snapshot_hour,
            )
            inferred = self._writer.persist_inferred_connections(
                snapshot_date,
                current_hour=now.hour,
                is_today=(snapshot_date == now.date()),
            )
            if inferred:
                logger.info(
                    "Persisted %d inferred connection rows for %s",
                    inferred,
                    snapshot_date,
                )
        except Exception as exc:
            logger.error("Hourly connection snapshot failed: %s", exc)
            raise
