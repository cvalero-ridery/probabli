# API Layer

FastAPI application exposing prediction pipeline outputs, live driver tracking, and Braze push proxy as REST endpoints.

## Routes

| Method | Path | Description |
|--------|------|-------------|
| GET | `/health` | Service liveness + last pipeline run timestamp |
| GET | `/api/predictions` | Per-driver hourly probabilities for a forecast date |
| GET | `/api/predictions/summary` | Fleet-wide average probabilities per hour |
| GET | `/api/drivers` | List of all drivers with activity status and shift |
| POST | `/api/push` | Proxy a push notification to the Braze REST API |
| GET | `/api/connections/live` | Current driver GPS positions from PostgreSQL |
| GET | `/api/connections/driver/{id}/state-history` | State change history for one driver |
| POST | `/api/pipeline/run` | Trigger pipeline run on demand |

## Data sources

| Endpoint group | Source | Why |
|----------------|--------|-----|
| Predictions, drivers | Latest CSV in `data/raw/` | Fast reads without loading the 166 MB SQLite DB |
| Connections (live) | PostgreSQL `driver_location_current` | Real-time data written by the tracker service |
| Push | Braze REST API (proxied) | Keeps API key server-side |

CSV filename pattern: `ecr_driver_forecast_raw_YYYY-MM-DD_to_YYYY-MM-DD.csv`

## Lifecycle

The app creates an asyncpg connection pool at startup (via FastAPI lifespan) and shares it across all PostgreSQL-backed routes. The pool connects to the `postgres` service (port 5433 on the host in beta).

## Running

**Beta** (local uvicorn with hot reload):

```bash
make start ENV=beta
# → http://localhost:8000/docs
```

**Production** (Docker):

```bash
make start ENV=prod
# → http://localhost:8000/docs
```
