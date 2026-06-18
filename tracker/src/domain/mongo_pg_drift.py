"""Compare MongoDB driver snapshots against PostgreSQL driver_location_current."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from typing import Any, Optional

from src.domain.entities.driver_event import DriverEvent
from src.domain.is_trip import trip_signature

STATE_FIELDS = ("is_active", "is_approved", "is_available")
_COORD_EPSILON = 1e-5


def _normalize_dt(value: Any) -> Optional[datetime]:
    if value is None:
        return None
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _coords_differ(mongo_lat: Optional[float], mongo_lng: Optional[float], pg: dict[str, Any]) -> bool:
    pg_lat, pg_lng = pg.get("lat"), pg.get("lng")
    if mongo_lat is None and mongo_lng is None:
        return False
    if mongo_lat is None or mongo_lng is None:
        return pg_lat is not None or pg_lng is not None
    if pg_lat is None or pg_lng is None:
        return True
    return abs(mongo_lat - float(pg_lat)) > _COORD_EPSILON or abs(mongo_lng - float(pg_lng)) > _COORD_EPSILON


def differs_from_postgres(event: DriverEvent, pg_row: Optional[dict[str, Any]]) -> bool:
    """True when Mongo snapshot does not match the tracker table row."""
    if pg_row is None:
        return True

    if str(pg_row.get("mongo_id") or "") != str(event.mongo_id or ""):
        return True

    for field in STATE_FIELDS:
        if event.__dict__.get(field) != pg_row.get(field):
            return True

    if trip_signature(event.is_trip) != trip_signature(pg_row.get("is_trip")):
        return True

    if _coords_differ(event.lat, event.lng, pg_row):
        return True

    mongo_lut = _normalize_dt(event.location_updated_time)
    pg_lut = _normalize_dt(pg_row.get("location_updated_time"))
    if mongo_lut is not None and pg_lut is not None and mongo_lut != pg_lut:
        return True

    return False


def state_change_event(
    event: DriverEvent,
    pg_row: Optional[dict[str, Any]],
) -> Optional[DriverEvent]:
    """Build a state-change event when reconciliation detects field drift."""
    if pg_row is None:
        return replace(
            event,
            operation_type="reconciliation",
            changed_fields=[f for f in STATE_FIELDS if event.__dict__.get(f) is not None],
        )

    changed = [
        field
        for field in STATE_FIELDS
        if event.__dict__.get(field) != pg_row.get(field)
    ]
    if not changed:
        return None

    return replace(
        event,
        operation_type="reconciliation",
        changed_fields=changed,
    )
