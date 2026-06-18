# Infrastructure Layer

Concrete adapters that implement domain ports and handle all external I/O (databases, filesystem, network).

## Rules

- Each adapter module implements exactly one domain port or provides a shared resource.
- All configuration is loaded from environment variables via `Settings`.
- No business logic — only I/O wiring.

## Structure

```
infrastructure/
├── config/
│   ├── settings.py          Pydantic settings loaded from .env
│   └── pipeline_params.py   Tuning constants (forecast days, recency weight, etc.)
├── database/
│   ├── redshift_adapter.py  DriverRepository — Redshift via psycopg2
│   ├── sqlite_adapter.py    PredictionStore — SQLite history DB
│   ├── postgresql_adapter.py  Query helpers for live tracking tables
│   └── db_pool.py           asyncpg connection pool (FastAPI lifespan)
└── cache/
    └── pickle_cache.py      Gzip-compressed pickle cache for Redshift data
```

## Adapters by data store

| Adapter | Store | Used by | Purpose |
|---------|-------|---------|---------|
| `RedshiftAdapter` | Amazon Redshift | Pipeline (scheduler) | Historical driver connection times |
| `SQLiteAdapter` | `data/db/predictions_history.db` | Pipeline | Prediction run history for calibration |
| `postgresql_adapter` + `db_pool` | PostgreSQL 16 (`postgres` service) | API (connections routes) | Live locations, state changes, predictions_current |
| `PickleCache` | `data/cache/*.pkl.gz` | Pipeline | Avoid 60s Redshift query on repeat runs |

## PostgreSQL tables (written by pipeline + tracker)

| Table | Writer | Content |
|-------|--------|---------|
| `dim_drivers` | Pipeline (`sync_postgres`) | Driver dimension with mongo_id |
| `predictions_current` | Pipeline (`sync_postgres`) | Latest forecast probabilities |
| `driver_location_current` | Tracker | Latest GPS position per driver |
| `driver_connections` | Tracker | Connection event log |
| `driver_state_changes` | Tracker | is_active / is_approved / is_available changes |

Schema is initialized automatically on first PostgreSQL start via `backend/db/001_schema.sql`.

## Configuration

Key environment variables (see `.env.example`):

| Variable | Default | Description |
|----------|---------|-------------|
| `REDSHIFT_*` | — | Redshift cluster credentials |
| `DATABASE_URL` | — | asyncpg DSN for the API |
| `DB_PATH` | `/app/data/db/predictions_history.db` | SQLite history path |
| `CACHE_DIR` | `/app/data/cache` | Pickle cache directory |
| `CORS_ORIGINS` | `http://localhost:5173` | Allowed frontend origin |
