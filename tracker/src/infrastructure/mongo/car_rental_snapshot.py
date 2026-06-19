"""
car_rental_snapshot.py — Bootstrap query: current state of all car_rentals from MongoDB.

On tracker startup, loads every car_rentals document so PostgreSQL has
assignment status even when the Change Stream has no new events.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from pymongo import MongoClient

from src.config.settings import Settings

logger = logging.getLogger(__name__)

_PROJECTION = {
    "_id": 1,
    "status": 1,
    "driver.unique_id": 1,
}


def _extract_driver_unique_id(doc: dict) -> int | None:
    driver = doc.get("driver")
    if not isinstance(driver, dict):
        return None
    raw = driver.get("unique_id")
    if raw is None:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _extract_status(doc: dict) -> int | None:
    raw = doc.get("status")
    if raw is None:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def fetch_car_rental_snapshots(
    client: MongoClient,
    settings: Settings,
) -> list[dict[str, Any]]:
    """Query MongoDB for all car_rentals documents."""
    collection = client[settings.MONGODB_DATABASE][settings.MONGODB_CAR_RENTALS_COLLECTION]
    captured_at = datetime.now(tz=timezone.utc)
    records: list[dict[str, Any]] = []

    for doc in collection.find({}, _PROJECTION):
        rental_id = str(doc.get("_id", ""))
        if not rental_id:
            continue
        records.append(
            {
                "rental_id": rental_id,
                "driver_unique_id": _extract_driver_unique_id(doc),
                "status": _extract_status(doc),
                "cluster_time": captured_at,
            }
        )

    logger.info("Car rental bootstrap snapshot fetched %d documents from MongoDB", len(records))
    return records
