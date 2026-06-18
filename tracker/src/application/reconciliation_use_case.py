"""
reconciliation_use_case.py — Periodic MongoDB ↔ PostgreSQL drift correction.

Runs as a secondary process: reads the authoritative MongoDB provider document
for every driver in dim_drivers, compares against driver_location_current,
and updates PostgreSQL when values differ.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from pymongo import MongoClient

from src.config.settings import Settings
from src.config.timezone import CARACAS_TZ
from src.domain.mongo_pg_drift import differs_from_postgres, state_change_event
from src.infrastructure.mongo.snapshot import fetch_driver_snapshots
from src.infrastructure.postgres.driver_registry import load_known_drivers

logger = logging.getLogger(__name__)


@dataclass
class ReconciliationResult:
    checked: int
    drifted: int
    locations_updated: int
    connections_updated: int
    state_changes: int
    inferred_rows: int


class ReconciliationUseCase:
    def __init__(self, batch_writer, settings: Settings) -> None:
        self._writer = batch_writer
        self._settings = settings

    def run_once(self) -> ReconciliationResult:
        known_ids, mongo_to_provider = load_known_drivers(self._settings.DATABASE_URL_SYNC)
        if not known_ids:
            logger.warning("Reconciliation skipped: no drivers in dim_drivers")
            return ReconciliationResult(0, 0, 0, 0, 0, 0)

        client: Optional[MongoClient] = None
        try:
            client = MongoClient(self._settings.MONGODB_URI)
            client.admin.command("ping")

            events = fetch_driver_snapshots(
                client,
                self._settings,
                known_ids,
                mongo_to_provider,
            )
            return self._reconcile(events)
        finally:
            if client:
                client.close()

    def _reconcile(self, events) -> ReconciliationResult:
        pg_by_id = self._writer.fetch_location_current()
        drifted = [e for e in events if differs_from_postgres(e, pg_by_id.get(e.provider_id))]

        if not drifted:
            logger.info(
                "Reconciliation OK: %d drivers checked, no drift",
                len(events),
            )
            return ReconciliationResult(
                checked=len(events),
                drifted=0,
                locations_updated=0,
                connections_updated=0,
                state_changes=0,
                inferred_rows=0,
            )

        locations_updated = self._writer.upsert_locations_snapshot(drifted)
        connections_updated = self._writer.upsert_connections_snapshot(
            drifted,
            source="reconciliation",
        )

        state_changes = 0
        for event in drifted:
            change = state_change_event(event, pg_by_id.get(event.provider_id))
            if change is not None:
                self._writer.insert_state_changes(change)
                state_changes += 1

        now = datetime.now(CARACAS_TZ)
        inferred_rows = self._writer.persist_inferred_connections(
            now.date(),
            current_hour=now.hour,
            is_today=True,
        )

        logger.info(
            "Reconciliation corrected drift: checked=%d drifted=%d "
            "locations=%d connections=%d state_changes=%d inferred=%d",
            len(events),
            len(drifted),
            locations_updated,
            connections_updated,
            state_changes,
            inferred_rows,
        )

        return ReconciliationResult(
            checked=len(events),
            drifted=len(drifted),
            locations_updated=locations_updated,
            connections_updated=connections_updated,
            state_changes=state_changes,
            inferred_rows=inferred_rows,
        )
