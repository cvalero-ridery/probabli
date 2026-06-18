"""Normalize activity status values from CSV/API to canonical English labels."""

from __future__ import annotations

ACTIVITY_STATUS_ALIASES: dict[str, str] = {
    "active": "active",
    "drifting": "drifting",
    "inactive": "inactive",
    "activo": "active",
    "derivando": "drifting",
    "inactivo": "inactive",
}


def normalize_activity_status(raw: str | None) -> str:
    if not raw:
        return "inactive"
    return ACTIVITY_STATUS_ALIASES.get(raw.strip().lower(), "inactive")
