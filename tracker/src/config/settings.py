"""
settings.py — Configuration for the live tracker service.

All values come from environment variables / .env file.
The .env file is shared with the main prob-connect project (mounted at /app/.env).
"""

import os
from pathlib import Path

from dotenv import load_dotenv

# The .env file is at the project root, mounted into the container at /app/.env
_ENV_PATH = Path("/app/.env")
if not _ENV_PATH.exists():
    # Local development fallback
    _ENV_PATH = Path(__file__).resolve().parents[3] / ".env"

load_dotenv(dotenv_path=_ENV_PATH)


class Settings:
    # ── MongoDB ──────────────────────────────────────────────
    MONGODB_URI: str = os.getenv("MONGODB_URI", "")
    MONGODB_DATABASE: str = os.getenv("MONGODB_DATABASE", "ridery")
    MONGODB_COLLECTION: str = os.getenv("MONGODB_COLLECTION", "providers")
    MONGODB_CAR_RENTALS_COLLECTION: str = os.getenv(
        "MONGODB_CAR_RENTALS_COLLECTION", "car_rentals"
    )

    # ── PostgreSQL ───────────────────────────────────────────
    # Sync DSN for psycopg2 (tracker uses sync writes)
    DATABASE_URL_SYNC: str = os.getenv(
        "DATABASE_URL_SYNC",
        os.getenv("DATABASE_URL", "").replace("postgresql+asyncpg://", "postgresql://"),
    )

    # ── Tracker tuning ───────────────────────────────────────
    TRACKER_LOCATION_FLUSH_SECONDS: int = int(
        os.getenv("TRACKER_LOCATION_FLUSH_SECONDS", "30")
    )
    TRACKER_CONNECTION_FLUSH_SECONDS: int = int(
        os.getenv("TRACKER_CONNECTION_FLUSH_SECONDS", "300")
    )
    TRACKER_RECONCILE_INTERVAL_SECONDS: int = int(
        os.getenv("TRACKER_RECONCILE_INTERVAL_SECONDS", "300")
    )
    TRACKER_BOOTSTRAP_ON_START: bool = os.getenv(
        "TRACKER_BOOTSTRAP_ON_START", "true"
    ).lower() in ("1", "true", "yes")
    RESUME_TOKEN_FILE: str = os.getenv(
        "TRACKER_RESUME_TOKEN_FILE", "/app/data/.resume_token_tracker.json"
    )
    CAR_RENTAL_RESUME_TOKEN_FILE: str = os.getenv(
        "CAR_RENTAL_RESUME_TOKEN_FILE", "/app/data/.resume_token_car_rentals.json"
    )
    TRACKER_CAR_GATE_ENABLED: bool = os.getenv(
        "TRACKER_CAR_GATE_ENABLED", "true"
    ).lower() in ("1", "true", "yes")

    # ── Logging ──────────────────────────────────────────────
    LOG_LEVEL: str = os.getenv("LOG_LEVEL", "INFO")

    def validate(self) -> None:
        errors = []
        if not self.MONGODB_URI:
            errors.append("MONGODB_URI is not set")
        if not self.DATABASE_URL_SYNC:
            errors.append("DATABASE_URL (or DATABASE_URL_SYNC) is not set")
        if errors:
            raise ValueError("; ".join(errors))
