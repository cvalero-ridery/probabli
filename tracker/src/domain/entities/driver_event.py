"""
driver_event.py — Domain entity for a single provider change event.

Only fields relevant to live tracking are captured here.
The entity is intentionally free of any infrastructure dependencies.
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, List, Optional


@dataclass
class DriverEvent:
    """
    A single change event from the MongoDB providers Change Stream,
    filtered and mapped for live tracking purposes.

    Attributes
    ----------
    event_captured_at:
        UTC wall-clock time this process received the event.
    cluster_time:
        Server-side MongoDB logical clock (UTC). More reliable than
        event_captured_at for ordering events.
    operation_type:
        'update' or 'replace'.
    resume_token:
        JSON-serialised change-stream resume token. Persisted after
        every successful flush for fault-tolerant restarts.
    provider_id:
        Business-level numeric driver ID (unique_id field in MongoDB).
    mongo_id:
        String representation of the provider document's _id (ObjectId).
    is_active:
        Current value of is_active (0 or 1). None if not in snapshot.
    is_approved:
        Current value of is_approved (0 or 1). None if not in snapshot.
    is_available:
        Current value of is_available (0 or 1). None if not in snapshot.
    is_trip:
        Current value of is_trip (array). None if not in snapshot.
    lat:
        Current latitude from providerLocation[0]. None if not present.
    lng:
        Current longitude from providerLocation[1]. None if not present.
    location_updated_time:
        Timestamp of the last location update from the provider document.
    changed_fields:
        List of tracked field names that changed in this event.
    """

    # Event metadata
    event_captured_at: datetime
    cluster_time: Optional[datetime]
    operation_type: str
    resume_token: str

    # Driver identity
    provider_id: int
    mongo_id: str

    # Tracked field snapshots (from fullDocument)
    is_active: Optional[int]
    is_approved: Optional[int]
    is_available: Optional[int]
    is_trip: Optional[List[Any]]
    lat: Optional[float]
    lng: Optional[float]
    location_updated_time: Optional[datetime]
    city: Optional[str] = None

    # Which fields actually changed in this event
    changed_fields: List[str] = field(default_factory=list)

    @property
    def has_location(self) -> bool:
        return self.lat is not None and self.lng is not None

    @property
    def has_state_change(self) -> bool:
        STATE_FIELDS = {"is_active", "is_approved", "is_available"}
        return bool(STATE_FIELDS.intersection(self.changed_fields))
