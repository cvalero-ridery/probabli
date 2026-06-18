"""
change_stream.py — MongoDB Change Stream adapter for live tracking.

Key differences from ridery-apolo's adapter:
- Filters by provider_id existing in dim_drivers (not is_approved)
- Tracks is_active, is_approved, is_available, is_trip, providerLocation
- Delegates to TrackerUseCase instead of CSV storage
- Loads known provider_ids from PostgreSQL on startup
"""

import json
import logging
import time
from datetime import datetime, timezone
from typing import Dict, Optional, Set

import psycopg2
import pymongo
from pymongo import MongoClient
from pymongo.errors import PyMongoError

from src.application.tracker_use_case import TrackerUseCase
from src.config.settings import Settings
from src.domain.entities.driver_event import DriverEvent
from src.domain.is_trip import normalize_is_trip
from src.infrastructure.repositories.resume_token import ResumeTokenRepository

logger = logging.getLogger(__name__)

# Fields we care about
TRACKED_FIELDS = frozenset([
    "is_active", "is_approved", "is_available", "is_trip", "providerLocation"
])

# MongoDB aggregation pipeline — server-side filter to reduce network traffic
PIPELINE = [
    {
        "$match": {
            "operationType": {"$in": ["update", "replace"]},
            "$or": [
                {"updateDescription.updatedFields.is_active": {"$exists": True}},
                {"updateDescription.updatedFields.is_approved": {"$exists": True}},
                {"updateDescription.updatedFields.is_available": {"$exists": True}},
                {"updateDescription.updatedFields.is_trip": {"$exists": True}},
                {"updateDescription.updatedFields.providerLocation": {"$exists": True}},
                {"updateDescription.updatedFields.providerLocation.0": {"$exists": True}},
                {"updateDescription.updatedFields.providerLocation.1": {"$exists": True}},
                {"operationType": "replace"},
            ],
        }
    }
]

_RECONNECT_DELAY_SECONDS = 5
_MAX_AWAIT_TIME_MS = 10_000
# Reload known driver IDs from PostgreSQL every 10 minutes
_DRIVER_RELOAD_INTERVAL_SECONDS = 600


class MongoChangeStreamAdapter:
    """
    Listens to MongoDB Change Stream and feeds events to TrackerUseCase.

    On startup, loads the set of known provider_ids from dim_drivers in
    PostgreSQL. Only events from these drivers are processed — others are
    silently skipped (with token advancement).

    The known set is reloaded periodically to pick up newly registered drivers.
    """

    def __init__(
        self,
        settings: Settings,
        use_case: TrackerUseCase,
        token_repo: ResumeTokenRepository,
    ) -> None:
        self._settings = settings
        self._use_case = use_case
        self._token_repo = token_repo
        self._running = False
        self._client: Optional[MongoClient] = None
        self._known_provider_ids: Set[int] = set()
        self._mongo_to_provider: Dict[str, int] = {}
        self._last_driver_reload: float = 0.0

    def start(self) -> None:
        self._running = True
        self._use_case.start()
        self._reload_known_drivers()
        self._run_bootstrap_snapshot()
        token = self._token_repo.load()
        logger.info("Starting change stream (resume_token=%s)", bool(token))

        while self._running:
            try:
                self._connect()
                self._run_stream(token)
            except PyMongoError as exc:
                if not self._running:
                    break
                logger.error("Change stream error: %s — reconnecting in %ss", exc, _RECONNECT_DELAY_SECONDS)
                self._disconnect()
                time.sleep(_RECONNECT_DELAY_SECONDS)
                token = self._token_repo.load()
            except Exception as exc:
                logger.critical("Unrecoverable error: %s", exc, exc_info=True)
                self._running = False
                raise

        logger.info("Change stream listener stopped.")
        self._disconnect()

    def stop(self) -> None:
        logger.info("Stop requested.")
        self._running = False

    def _connect(self) -> None:
        if self._client:
            self._disconnect()
        self._client = MongoClient(self._settings.MONGODB_URI)
        self._client.admin.command("ping")
        logger.info("Connected to MongoDB.")

    def _disconnect(self) -> None:
        if self._client:
            try:
                self._client.close()
            except Exception:
                pass
            self._client = None

    def _reload_known_drivers(self) -> None:
        """Load all provider_ids from dim_drivers in PostgreSQL."""
        try:
            conn = psycopg2.connect(self._settings.DATABASE_URL_SYNC)
            with conn.cursor() as cur:
                cur.execute("SELECT provider_id, mongo_id FROM dim_drivers")
                rows = cur.fetchall()
            conn.close()
            self._known_provider_ids = {row[0] for row in rows}
            # Also build mongo_id -> provider_id map for lookup by ObjectId
            self._mongo_to_provider = {row[1]: row[0] for row in rows if row[1]}
            self._last_driver_reload = time.time()
            logger.info("Loaded %d known drivers from dim_drivers", len(self._known_provider_ids))
        except Exception as exc:
            logger.error("Failed to load known drivers from PostgreSQL: %s", exc)

    def _maybe_reload_drivers(self) -> None:
        if time.time() - self._last_driver_reload > _DRIVER_RELOAD_INTERVAL_SECONDS:
            self._reload_known_drivers()

    def _run_bootstrap_snapshot(self) -> None:
        """Query MongoDB for current state of all drivers in dim_drivers."""
        if not self._settings.TRACKER_BOOTSTRAP_ON_START:
            logger.info("Bootstrap snapshot disabled (TRACKER_BOOTSTRAP_ON_START=false)")
            return
        from src.infrastructure.mongo.snapshot import fetch_driver_snapshots

        try:
            self._connect()
            events = fetch_driver_snapshots(
                self._client,
                self._settings,
                self._known_provider_ids,
                self._mongo_to_provider,
            )
            self._use_case.bootstrap_from_snapshot(events)
        except Exception as exc:
            logger.error("Bootstrap snapshot failed: %s", exc, exc_info=True)

    def _run_stream(self, resume_token: Optional[dict]) -> None:
        collection = self._client[self._settings.MONGODB_DATABASE][self._settings.MONGODB_COLLECTION]
        watch_kwargs = {
            "full_document": "updateLookup",
            "max_await_time_ms": _MAX_AWAIT_TIME_MS,
        }
        if resume_token:
            watch_kwargs["resume_after"] = resume_token

        logger.info("Opening change stream on %s.%s", self._settings.MONGODB_DATABASE, self._settings.MONGODB_COLLECTION)

        with collection.watch(PIPELINE, **watch_kwargs) as stream:
            for change in stream:
                if not self._running:
                    break
                self._maybe_reload_drivers()
                self._process_event(change)

    def _process_event(self, change: dict) -> None:
        token = change["_id"]
        full_doc = change.get("fullDocument") or {}

        # Resolve provider_id — try unique_id first, then lookup by mongo ObjectId
        provider_id = full_doc.get("unique_id")
        if provider_id is not None:
            provider_id = int(provider_id)
        else:
            mongo_oid = str(full_doc.get("_id", ""))
            provider_id = self._mongo_to_provider.get(mongo_oid)

        # Skip if not in our known drivers set
        if provider_id is None or provider_id not in self._known_provider_ids:
            self._token_repo.save(token)
            return

        # Determine which tracked fields changed
        op_type = change.get("operationType", "")
        changed_fields = self._extract_changed_fields(change, op_type)

        if not changed_fields:
            self._token_repo.save(token)
            return

        # Build domain entity
        event = self._build_entity(change, full_doc, provider_id, changed_fields)

        # Handle via use case
        self._use_case.handle_event(event)

        # Advance resume token AFTER successful handling
        self._token_repo.save(token)

    def _extract_changed_fields(self, change: dict, op_type: str) -> list:
        if op_type == "replace":
            return list(TRACKED_FIELDS)
        updated = (change.get("updateDescription") or {}).get("updatedFields") or {}
        matched = []
        for field in TRACKED_FIELDS:
            if any(k == field or k.startswith(f"{field}.") for k in updated):
                matched.append(field)
        return matched

    def _build_entity(self, change: dict, full_doc: dict, provider_id: int, changed_fields: list) -> DriverEvent:
        # Cluster time
        raw_ct = change.get("clusterTime")
        cluster_time = None
        if raw_ct is not None:
            cluster_time = datetime.fromtimestamp(raw_ct.time, tz=timezone.utc)

        # location_updated_time
        raw_lut = full_doc.get("location_updated_time")
        location_updated_time = None
        if isinstance(raw_lut, datetime):
            location_updated_time = raw_lut

        # Coordinates — DB stores [lat, lng]
        loc = full_doc.get("providerLocation")
        lat = float(loc[0]) if isinstance(loc, list) and len(loc) >= 2 else None
        lng = float(loc[1]) if isinstance(loc, list) and len(loc) >= 2 else None

        raw_city = full_doc.get("city")
        city = str(raw_city).strip().lower() if raw_city else None

        return DriverEvent(
            event_captured_at=datetime.now(tz=timezone.utc),
            cluster_time=cluster_time,
            operation_type=change.get("operationType", ""),
            resume_token=json.dumps(change["_id"], default=str),
            provider_id=provider_id,
            mongo_id=str(full_doc.get("_id", "")),
            is_active=full_doc.get("is_active"),
            is_approved=full_doc.get("is_approved"),
            is_available=full_doc.get("is_available"),
            is_trip=normalize_is_trip(full_doc.get("is_trip")),
            lat=lat,
            lng=lng,
            location_updated_time=location_updated_time,
            city=city,
            changed_fields=changed_fields,
        )
