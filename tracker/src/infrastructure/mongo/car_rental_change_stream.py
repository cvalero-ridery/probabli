"""
car_rental_change_stream.py — MongoDB Change Stream adapter for car_rentals.

Tracks status and driver.unique_id changes and writes to car_rentals_status
in PostgreSQL. Runs as a second watcher alongside the providers stream.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Optional

from pymongo import MongoClient
from pymongo.errors import PyMongoError

from src.config.settings import Settings
from src.infrastructure.mongo.car_rental_snapshot import (
    _extract_driver_unique_id,
    _extract_status,
    fetch_car_rental_snapshots,
)
from src.infrastructure.postgres.batch_writer import PostgreSQLBatchWriter
from src.infrastructure.repositories.resume_token import ResumeTokenRepository

logger = logging.getLogger(__name__)

_RECONNECT_DELAY_SECONDS = 5
_MAX_AWAIT_TIME_MS = 10_000

# Server-side filter: status or driver assignment changes, plus all inserts/replaces/deletes
PIPELINE = [
    {
        "$match": {
            "operationType": {"$in": ["insert", "update", "replace", "delete"]},
            "$or": [
                {"operationType": "insert"},
                {"operationType": "replace"},
                {"operationType": "delete"},
                {"updateDescription.updatedFields.status": {"$exists": True}},
                {"updateDescription.updatedFields.driver": {"$exists": True}},
                {"updateDescription.updatedFields.driver.unique_id": {"$exists": True}},
            ],
        }
    }
]


class CarRentalChangeStreamAdapter:
    """
    Listens to MongoDB Change Stream on car_rentals and writes to
    car_rentals_status in PostgreSQL.
    """

    def __init__(
        self,
        settings: Settings,
        batch_writer: PostgreSQLBatchWriter,
        token_repo: ResumeTokenRepository,
    ) -> None:
        self._settings = settings
        self._writer = batch_writer
        self._token_repo = token_repo
        self._running = False
        self._client: Optional[MongoClient] = None

    def start(self) -> None:
        self._running = True
        self._run_bootstrap_snapshot()
        token = self._token_repo.load()
        logger.info("Starting car_rentals change stream (resume_token=%s)", bool(token))

        while self._running:
            try:
                self._connect()
                self._run_stream(token)
            except PyMongoError as exc:
                if not self._running:
                    break
                logger.error(
                    "car_rentals change stream error: %s — reconnecting in %ss",
                    exc,
                    _RECONNECT_DELAY_SECONDS,
                )
                self._disconnect()
                time.sleep(_RECONNECT_DELAY_SECONDS)
                token = self._token_repo.load()
            except Exception as exc:
                logger.critical("car_rentals unrecoverable error: %s", exc, exc_info=True)
                self._running = False
                raise

        logger.info("car_rentals change stream listener stopped.")
        self._disconnect()

    def stop(self) -> None:
        logger.info("car_rentals stop requested.")
        self._running = False

    def _connect(self) -> None:
        if self._client:
            self._disconnect()
        self._client = MongoClient(self._settings.MONGODB_URI)
        self._client.admin.command("ping")
        logger.info("car_rentals watcher connected to MongoDB.")

    def _disconnect(self) -> None:
        if self._client:
            try:
                self._client.close()
            except Exception:
                pass
            self._client = None

    def _run_bootstrap_snapshot(self) -> None:
        if not self._settings.TRACKER_BOOTSTRAP_ON_START:
            logger.info(
                "car_rentals bootstrap snapshot disabled (TRACKER_BOOTSTRAP_ON_START=false)"
            )
            return
        try:
            self._connect()
            records = fetch_car_rental_snapshots(self._client, self._settings)
            if records:
                self._writer.upsert_car_rentals_snapshot(records)
            else:
                logger.warning("car_rentals bootstrap snapshot: no documents found")
        except Exception as exc:
            logger.error("car_rentals bootstrap snapshot failed: %s", exc, exc_info=True)

    def _run_stream(self, resume_token: Optional[dict]) -> None:
        collection = self._client[self._settings.MONGODB_DATABASE][
            self._settings.MONGODB_CAR_RENTALS_COLLECTION
        ]
        watch_kwargs = {
            "full_document": "updateLookup",
            "max_await_time_ms": _MAX_AWAIT_TIME_MS,
        }
        if resume_token:
            watch_kwargs["resume_after"] = resume_token

        logger.info(
            "Opening car_rentals change stream on %s.%s",
            self._settings.MONGODB_DATABASE,
            self._settings.MONGODB_CAR_RENTALS_COLLECTION,
        )

        with collection.watch(PIPELINE, **watch_kwargs) as stream:
            for change in stream:
                if not self._running:
                    break
                self._process_event(change)

    def _process_event(self, change: dict) -> None:
        token = change["_id"]
        op_type = change.get("operationType", "")

        try:
            if op_type == "delete":
                doc_key = change.get("documentKey") or {}
                rental_id = str(doc_key.get("_id", ""))
                if rental_id:
                    self._writer.delete_car_rental(rental_id)
                    logger.info("car_rentals delete: rental_id=%s", rental_id)
            else:
                full_doc = change.get("fullDocument") or {}
                rental_id = str(full_doc.get("_id", ""))
                if not rental_id:
                    self._token_repo.save(token)
                    return

                raw_ct = change.get("clusterTime")
                cluster_time = None
                if raw_ct is not None:
                    cluster_time = datetime.fromtimestamp(raw_ct.time, tz=timezone.utc)

                driver_unique_id = _extract_driver_unique_id(full_doc)
                status = _extract_status(full_doc)

                self._writer.upsert_car_rental(
                    rental_id=rental_id,
                    driver_unique_id=driver_unique_id,
                    status=status,
                    cluster_time=cluster_time,
                )
                logger.debug(
                    "car_rentals upsert: rental_id=%s driver=%s status=%s",
                    rental_id,
                    driver_unique_id,
                    status,
                )

            self._token_repo.save(token)
        except Exception as exc:
            logger.error("car_rentals event processing failed: %s", exc, exc_info=True)
            raise
