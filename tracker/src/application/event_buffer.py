"""
event_buffer.py — Thread-safe in-memory buffer for driver events.

Separates high-frequency location events (flushed every 30s) from
lower-frequency connection events (flushed every 5 min).

Design:
- location_buffer: keeps only the LATEST event per provider_id
  (no point in flushing 30 stale positions for the same driver)
- connection_buffer: keeps ALL events (for accurate calibration data)
- state_changes: NOT buffered — written immediately (low volume, high value)
"""

import logging
import threading
from typing import Dict, List

from src.domain.entities.driver_event import DriverEvent

logger = logging.getLogger(__name__)


class EventBuffer:
    """
    Two-tier in-memory buffer:

    1. location_buffer  — latest position per driver (dict keyed by provider_id)
    2. connection_buffer — all events (list, for history/calibration)

    Both are protected by a single lock. Flush methods return a snapshot
    and clear the buffer atomically.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # Latest location per driver (overwrites older positions)
        self._location_buffer: Dict[int, DriverEvent] = {}
        # All events (for driver_connections table)
        self._connection_buffer: List[DriverEvent] = []

    def add(self, event: DriverEvent) -> None:
        """Add an event to both buffers."""
        with self._lock:
            if event.has_location:
                self._location_buffer[event.provider_id] = event
            self._connection_buffer.append(event)

    def flush_locations(self) -> List[DriverEvent]:
        """
        Return all buffered location events and clear the location buffer.
        Returns the latest event per driver (deduplication is free).
        """
        with self._lock:
            events = list(self._location_buffer.values())
            self._location_buffer.clear()
        logger.debug("Location flush: %d unique drivers", len(events))
        return events

    def flush_connections(self) -> List[DriverEvent]:
        """
        Return all buffered connection events and clear the connection buffer.
        """
        with self._lock:
            events = list(self._connection_buffer)
            self._connection_buffer.clear()
        logger.debug("Connection flush: %d events", len(events))
        return events

    @property
    def location_count(self) -> int:
        with self._lock:
            return len(self._location_buffer)

    @property
    def connection_count(self) -> int:
        with self._lock:
            return len(self._connection_buffer)
