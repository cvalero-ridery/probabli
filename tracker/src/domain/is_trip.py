"""Helpers for MongoDB providers.is_trip (array of active trip references)."""

from __future__ import annotations

import json
from typing import Any, List, Optional


def normalize_is_trip(raw: Any) -> Optional[List[Any]]:
    """Return the trip list when present, otherwise None."""
    if isinstance(raw, list):
        return raw
    return None


def is_trip_active(raw: Any) -> bool:
    """True when is_trip is a non-empty array."""
    return isinstance(raw, list) and len(raw) > 0


def trip_signature(raw: Any) -> str:
    """Stable JSON signature for drift comparison."""
    if not isinstance(raw, list):
        return "null"
    return json.dumps(raw, sort_keys=True, default=str)
