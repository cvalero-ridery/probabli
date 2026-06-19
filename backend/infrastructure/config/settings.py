"""
settings.py — Application settings loaded from environment variables / .env file.

All secrets (database credentials, API keys) must be set as environment
variables or in a .env file. Never hardcode secrets in source code.

Usage
-----
    from infrastructure.config.settings import get_settings

    settings = get_settings()
    print(settings.redshift_host)
"""

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings with automatic loading from .env file.

    Pydantic-settings reads values from:
    1. Environment variables (highest priority)
    2. The .env file in the working directory
    3. Default values defined below

    Field names map to environment variable names in UPPER_SNAKE_CASE.
    E.g. ``redshift_host`` reads from ``REDSHIFT_HOST``.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
    )

    # ── Redshift connection ──────────────────────────────────────
    redshift_host: str
    redshift_port: int = 5439
    redshift_db: str
    redshift_user: str
    redshift_password: str

    # ── Braze REST API ───────────────────────────────────────────
    braze_endpoint: str = "https://rest.iad-07.braze.com/messages/send"
    braze_api_key: str

    # ── File paths ───────────────────────────────────────────────
    data_dir: Path = Path("/app/data")
    cache_dir: Path = Path("/app/data/cache")
    db_path: Path = Path("/app/data/db/predictions_history.db")

    # ── PostgreSQL (via PgBouncer or direct) ────────────────────
    database_url: str = "postgresql+asyncpg://prob_connect:changeme@localhost:5432/prob_connect"

    # ── PostgreSQL credentials (for Docker service) ─────────────
    postgres_db: str = "prob_connect"
    postgres_user: str = "prob_connect"
    postgres_password: str = "changeme"

    # ── Real-time webhook (future) ───────────────────────────────
    realtime_webhook_secret: str = ""

    # ── Car rental gate (tracker car_rentals watcher) ────────────
    tracker_car_gate_enabled: bool = True

    # ── API server ───────────────────────────────────────────────
    api_host: str = "0.0.0.0"
    api_port: int = 8000
    cors_origins: str = "http://localhost:5173"

    @property
    def cors_origins_list(self) -> list[str]:
        """Parse the comma-separated CORS origins string into a list."""
        return [origin.strip() for origin in self.cors_origins.split(",")]


_settings: Settings | None = None


def get_settings() -> Settings:
    """Return the singleton Settings instance (lazy initialization).

    The .env file is read only once. Subsequent calls return the cached instance.
    """
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings
