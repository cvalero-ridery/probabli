"""
reconcile_main.py — Secondary process: MongoDB ↔ PostgreSQL reconciliation.

Polls MongoDB every TRACKER_RECONCILE_INTERVAL_SECONDS (default 5 min),
compares fleet state against driver_location_current, and corrects drift.

Usage:
    python reconcile_main.py
"""

from __future__ import annotations

import logging
import signal
import sys
import time

from src.application.reconciliation_use_case import ReconciliationUseCase
from src.config.settings import Settings
from src.infrastructure.postgres.batch_writer import PostgreSQLBatchWriter


def _configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s  %(levelname)-8s  %(name)s  %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=[logging.StreamHandler(sys.stdout)],
    )


def main() -> None:
    settings = Settings()
    _configure_logging(settings.LOG_LEVEL)

    logger = logging.getLogger(__name__)
    logger.info(
        "Starting prob-connect Mongo reconciliation worker (every %ds) …",
        settings.TRACKER_RECONCILE_INTERVAL_SECONDS,
    )

    try:
        settings.validate()
    except ValueError as exc:
        logger.critical("Configuration error: %s", exc)
        sys.exit(1)

    writer = PostgreSQLBatchWriter(database_url=settings.DATABASE_URL_SYNC)
    use_case = ReconciliationUseCase(writer, settings)
    running = True

    def _on_shutdown(signum, _frame):
        nonlocal running
        logger.info("Received signal %s — shutting down …", signum)
        running = False

    signal.signal(signal.SIGINT, _on_shutdown)
    signal.signal(signal.SIGTERM, _on_shutdown)

    while running:
        try:
            use_case.run_once()
        except Exception as exc:
            logger.error("Reconciliation cycle failed: %s", exc, exc_info=True)

        if not running:
            break

        logger.debug(
            "Next reconciliation in %ds",
            settings.TRACKER_RECONCILE_INTERVAL_SECONDS,
        )
        for _ in range(settings.TRACKER_RECONCILE_INTERVAL_SECONDS):
            if not running:
                break
            time.sleep(1)

    logger.info("Reconciliation worker stopped cleanly.")


if __name__ == "__main__":
    main()
