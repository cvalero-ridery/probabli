"""
main.py — Entry point for the prob-connect Live Tracker.

Listens to MongoDB Change Streams on providers and car_rentals collections
and writes location, state, and car-assignment updates to PostgreSQL.

Usage:
    python main.py

Stop with Ctrl+C or SIGTERM.
"""

import logging
import signal
import sys
import threading

from src.config.settings import Settings
from src.infrastructure.mongo.car_rental_change_stream import CarRentalChangeStreamAdapter
from src.infrastructure.mongo.change_stream import MongoChangeStreamAdapter
from src.infrastructure.postgres.batch_writer import PostgreSQLBatchWriter
from src.infrastructure.repositories.resume_token import ResumeTokenRepository
from src.application.tracker_use_case import TrackerUseCase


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
    logger.info("Starting prob-connect Live Tracker …")

    try:
        settings.validate()
    except ValueError as exc:
        logger.critical("Configuration error: %s", exc)
        sys.exit(1)

    # Wire up components
    batch_writer = PostgreSQLBatchWriter(database_url=settings.DATABASE_URL_SYNC)
    token_repo = ResumeTokenRepository(token_file=settings.RESUME_TOKEN_FILE)
    use_case = TrackerUseCase(
        batch_writer=batch_writer,
        location_flush_seconds=settings.TRACKER_LOCATION_FLUSH_SECONDS,
        connection_flush_seconds=settings.TRACKER_CONNECTION_FLUSH_SECONDS,
    )
    listener = MongoChangeStreamAdapter(
        settings=settings,
        use_case=use_case,
        token_repo=token_repo,
    )

    car_rental_listener: CarRentalChangeStreamAdapter | None = None
    car_rental_thread: threading.Thread | None = None
    if settings.TRACKER_CAR_GATE_ENABLED:
        car_rental_token_repo = ResumeTokenRepository(
            token_file=settings.CAR_RENTAL_RESUME_TOKEN_FILE
        )
        car_rental_listener = CarRentalChangeStreamAdapter(
            settings=settings,
            batch_writer=batch_writer,
            token_repo=car_rental_token_repo,
        )
        car_rental_thread = threading.Thread(
            target=car_rental_listener.start,
            name="car-rentals-watcher",
            daemon=True,
        )
        car_rental_thread.start()
        logger.info("car_rentals watcher started on background thread")
    else:
        logger.info("car_rentals watcher disabled (TRACKER_CAR_GATE_ENABLED=false)")

    def _on_shutdown(signum, _frame):
        logger.info("Received signal %s — shutting down …", signum)
        listener.stop()
        if car_rental_listener is not None:
            car_rental_listener.stop()

    signal.signal(signal.SIGINT, _on_shutdown)
    signal.signal(signal.SIGTERM, _on_shutdown)

    try:
        listener.start()
    finally:
        if car_rental_listener is not None:
            car_rental_listener.stop()
        if car_rental_thread is not None and car_rental_thread.is_alive():
            car_rental_thread.join(timeout=10)
        logger.info("Flushing buffers and shutting down …")
        use_case.shutdown()
        logger.info("Tracker stopped cleanly.")


if __name__ == "__main__":
    main()
