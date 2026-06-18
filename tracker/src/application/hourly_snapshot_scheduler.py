"""
hourly_snapshot_scheduler.py — Fire a fleet connection snapshot at each Caracas hour boundary.

At the top of hour H, writes the state of every driver in driver_location_current
for the hour that just ended (H-1). This ensures hours with no change-stream events
still get a connected/disconnected record.
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta
from typing import Callable, Optional

from src.config.timezone import CARACAS_TZ

logger = logging.getLogger(__name__)


class HourlySnapshotScheduler:
    def __init__(self, snapshot_fn: Callable[[], None]) -> None:
        self._snapshot_fn = snapshot_fn
        self._timer: Optional[threading.Timer] = None
        self._running = False

    def start(self) -> None:
        self._running = True
        self._schedule_next()
        logger.info("HourlySnapshotScheduler started (Caracas timezone)")

    def stop(self) -> None:
        self._running = False
        if self._timer:
            self._timer.cancel()
            self._timer = None

    def _seconds_until_next_caracas_hour(self) -> float:
        now = datetime.now(CARACAS_TZ)
        next_boundary = now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
        return max((next_boundary - now).total_seconds(), 1.0)

    def _schedule_next(self) -> None:
        if not self._running:
            return
        delay = self._seconds_until_next_caracas_hour()
        self._timer = threading.Timer(delay, self._run_and_reschedule)
        self._timer.daemon = True
        self._timer.start()
        logger.debug("Next hourly snapshot in %.0fs", delay)

    def _run_and_reschedule(self) -> None:
        try:
            self._snapshot_fn()
        except Exception as exc:
            logger.error("Hourly snapshot error: %s", exc)
        finally:
            self._schedule_next()
