# Tracker

Live driver tracking service. Listens to the MongoDB Change Stream on the `providers` collection and writes location and connection events to PostgreSQL in efficient batches.

## Role in the system

```
MongoDB (providers collection)
      │  Change Stream (insert/update/replace)
      ▼
TrackerUseCase
      ├── driver_location_current   UPSERT every 30s (latest GPS position)
      ├── driver_connections        INSERT every 5 min (connection events)
      └── driver_state_changes      Immediate write on is_active/is_approved/is_available change
      ▼
PostgreSQL
      │
      ▼
Backend API  GET /api/connections/live  →  Frontend map (port 5173)
```

### Operational status (UI)

| `is_active` | `is_approved` | `is_available` | `is_trip` | Meaning |
|-------------|---------------|----------------|-----------|---------|
| 1 | 1 | 1 | * | Está esperando viaje |
| 1 | 1 | 0 | non-empty array | Está en viaje |
| 0 | * | * | * | No está conectado |

See `docs/DOMAIN.md` and `frontend/src/lib/driverConnectionStatus.ts`.

## Startup bootstrap snapshot

On startup (before opening the Change Stream), the tracker queries MongoDB for the **current document** of every driver in `dim_drivers`. This avoids gaps when the fleet is quiet and no change events arrive after a restart.

| Target table | When | Notes |
|--------------|------|-------|
| `driver_location_current` | Immediate UPSERT | Includes drivers without GPS (state only) |
| `driver_connections` | Immediate UPSERT | Current Caracas hour, source `bootstrap_snapshot` |

Disable with `TRACKER_BOOTSTRAP_ON_START=false`. The Change Stream still handles live updates after bootstrap.

## Write strategy

| Target table | Flush interval | Trigger |
|--------------|----------------|---------|
| `driver_location_current` | 30s (configurable) | Buffered location updates |
| `driver_connections` | 5 min (configurable) | Buffered connection events |
| `driver_state_changes` | Immediate | `is_active`, `is_approved`, or `is_available` change |

## MongoDB reconciliation (secondary process)

A separate worker (`tracker-reconcile`) runs every **5 minutes** (configurable via `TRACKER_RECONCILE_INTERVAL_SECONDS`). It:

1. Queries MongoDB for the current document of every driver in `dim_drivers`
2. Compares `is_active`, `is_approved`, `is_available`, `is_trip`, GPS, and `location_updated_time` against `driver_location_current`
3. Updates PostgreSQL only when drift is detected (`source=reconciliation` in `driver_connections`)

```bash
docker compose logs -f tracker-reconcile
```

## Configuration

All settings come from `.env` (see `.env.example`):

| Variable | Default | Description |
|----------|---------|-------------|
| `MONGODB_URI` | — | MongoDB Atlas connection string |
| `MONGODB_DATABASE` | `ridery` | Database name |
| `MONGODB_COLLECTION` | `providers` | Collection to watch |
| `DATABASE_URL_SYNC` | derived from `DATABASE_URL` | psycopg2 DSN (no asyncpg) |
| `TRACKER_LOCATION_FLUSH_SECONDS` | `30` | Location batch interval |
| `TRACKER_CONNECTION_FLUSH_SECONDS` | `300` | Connection batch interval |
| `TRACKER_RECONCILE_INTERVAL_SECONDS` | `300` | MongoDB ↔ PostgreSQL reconciliation interval |
| `TRACKER_BOOTSTRAP_ON_START` | `true` | Query MongoDB for full fleet state on startup |
| `TRACKER_RESUME_TOKEN_FILE` | `/app/data/.resume_token_tracker.json` | Resume token for stream recovery |

## Running

**Production** — started automatically with `make start ENV=prod`.

**Beta** — Postgres and Tracker run in Docker while backend/frontend run locally:

```bash
make start ENV=beta
```

**Logs:**

```bash
docker compose logs -f tracker
```

## Project structure

```
tracker/
├── main.py                          Entry point
├── src/
│   ├── config/settings.py           Pydantic settings from env
│   ├── domain/entities/             DriverEvent value object
│   ├── application/
│   │   ├── tracker_use_case.py      Orchestrator + flush timers
│   │   └── event_buffer.py          In-memory event buffer
│   └── infrastructure/
│       ├── mongo/
│       │   ├── change_stream.py   MongoDB Change Stream adapter
│       │   └── snapshot.py        Startup fleet state query
│       ├── postgres/batch_writer.py PostgreSQL batch UPSERT/INSERT
│       └── repositories/resume_token.py  Stream resume token persistence
└── Dockerfile
```

## Resume tokens

The tracker persists its MongoDB Change Stream resume token to `tracker/data/.resume_token_tracker.json`. On restart, it resumes from the last processed event instead of replaying the full history.
