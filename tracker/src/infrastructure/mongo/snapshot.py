"""
snapshot.py — Bootstrap query: current state of all known drivers from MongoDB.

On tracker startup, loads every provider in dim_drivers so PostgreSQL has
positions and connection status even when the Change Stream has no new events.
"""

import logging
from datetime import datetime, timezone
from typing import Dict, List, Set

from bson import ObjectId
from pymongo import MongoClient

from src.config.settings import Settings
from src.domain.entities.driver_event import DriverEvent
from src.domain.is_trip import normalize_is_trip

logger = logging.getLogger(__name__)

_TRACKED_FIELDS = ["is_active", "is_approved", "is_available", "is_trip", "providerLocation"]
_PROJECTION = {
    "unique_id": 1,
    "_id": 1,
    "is_active": 1,
    "is_approved": 1,
    "is_available": 1,
    "is_trip": 1,
    "providerLocation": 1,
    "location_updated_time": 1,
    "city": 1,
}
_BATCH_SIZE = 500


def fetch_driver_snapshots(
    client: MongoClient,
    settings: Settings,
    known_provider_ids: Set[int],
    mongo_to_provider: Dict[str, int],
) -> List[DriverEvent]:
    """Query MongoDB for the current document of each driver in dim_drivers."""
    if not known_provider_ids:
        logger.warning("Bootstrap snapshot skipped: no drivers in dim_drivers")
        return []

    collection = client[settings.MONGODB_DATABASE][settings.MONGODB_COLLECTION]
    events: List[DriverEvent] = []
    found_ids: Set[int] = set()
    captured_at = datetime.now(tz=timezone.utc)

    ids_list = list(known_provider_ids)
    for i in range(0, len(ids_list), _BATCH_SIZE):
        chunk = ids_list[i : i + _BATCH_SIZE]
        for doc in collection.find({"unique_id": {"$in": chunk}}, _PROJECTION):
            provider_id = int(doc["unique_id"])
            found_ids.add(provider_id)
            events.append(_doc_to_event(doc, provider_id, captured_at))

    # Drivers linked only by mongo_id in dim_drivers
    missing_by_mongo = [
        mongo_id
        for mongo_id, provider_id in mongo_to_provider.items()
        if provider_id in known_provider_ids and provider_id not in found_ids and mongo_id
    ]
    for i in range(0, len(missing_by_mongo), _BATCH_SIZE):
        chunk = missing_by_mongo[i : i + _BATCH_SIZE]
        oids = []
        oid_to_provider: Dict[str, int] = {}
        for mid in chunk:
            try:
                oid = ObjectId(mid)
            except Exception:
                continue
            oids.append(oid)
            oid_to_provider[str(oid)] = mongo_to_provider[mid]
        if not oids:
            continue
        for doc in collection.find({"_id": {"$in": oids}}, _PROJECTION):
            provider_id = oid_to_provider.get(str(doc["_id"]))
            if provider_id is None or provider_id in found_ids:
                continue
            found_ids.add(provider_id)
            events.append(_doc_to_event(doc, provider_id, captured_at))

    logger.info(
        "Bootstrap snapshot fetched %d / %d drivers from MongoDB",
        len(events),
        len(known_provider_ids),
    )
    return events


def _doc_to_event(doc: dict, provider_id: int, captured_at: datetime) -> DriverEvent:
    loc = doc.get("providerLocation")
    lat = float(loc[0]) if isinstance(loc, list) and len(loc) >= 2 else None
    lng = float(loc[1]) if isinstance(loc, list) and len(loc) >= 2 else None

    raw_lut = doc.get("location_updated_time")
    location_updated_time = raw_lut if isinstance(raw_lut, datetime) else None

    changed = list(_TRACKED_FIELDS)

    raw_city = doc.get("city")
    city = str(raw_city).strip().lower() if raw_city else None

    return DriverEvent(
        event_captured_at=captured_at,
        cluster_time=location_updated_time,
        operation_type="snapshot",
        resume_token="bootstrap",
        provider_id=provider_id,
        mongo_id=str(doc.get("_id", "")),
        is_active=doc.get("is_active"),
        is_approved=doc.get("is_approved"),
        is_available=doc.get("is_available"),
        is_trip=normalize_is_trip(doc.get("is_trip")),
        lat=lat,
        lng=lng,
        location_updated_time=location_updated_time,
        city=city,
        changed_fields=changed,
    )
