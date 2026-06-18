# prob-connect

Predicts the probability that each ECR driver will be connected at each hour of the next 5 days. Used by the Ridery operations team to send targeted push notifications, plan supply coverage, and monitor live driver locations.

## Quick start

```bash
git clone <repo-url> prob-connect && cd prob-connect
cp .env.example .env          # fill in Redshift, Braze, MongoDB credentials
make start ENV=beta           # local dev — Vite on :5173, hot reload
# or
make start ENV=prod           # full Docker stack for production
make pipeline                 # run first prediction (prod mode only)
```

Then open:
- **Frontend** → http://localhost:5173
- **API docs** → http://localhost:8000/docs

## The 6 services

| Service | Port | Role |
|---------|------|------|
| **backend** | 8000 | FastAPI REST API — predictions, drivers, live connections, Braze push proxy |
| **frontend** | 5173 | React + Vite dashboard (dev server in beta; nginx static build in prod) |
| **scheduler** | — | Cron container that runs the prediction pipeline 3×/day (06:00, 12:00, 18:00 VET) |
| **climate-sync** | — | Daily cron — backfills yesterday's rain (`climate_historical`); hourly cron — 7-day forecast (`climate_forecast`) + rain-adjusted predictions |
| **tracker** | — | MongoDB Change Stream listener → writes live driver locations to PostgreSQL |
| **postgres** | 5433 | PostgreSQL 16 — live tracking data, predictions_current, dim_drivers, climate_historical, climate_forecast |

### How they connect

```
Redshift ──→ scheduler/backend (pipeline) ──→ CSV + SQLite + PostgreSQL
Open-Meteo ──→ climate-sync ──→ PostgreSQL (climate_historical, climate_forecast)
MongoDB  ──→ tracker ──→ PostgreSQL (driver_location_current, driver_connections)
PostgreSQL + CSV ──→ backend (API) ──→ frontend (dashboard)
Braze    ←── backend (push proxy) ←── frontend (segmentation UI)
```

## Environments

| Command | What runs where | Use case |
|---------|-----------------|----------|
| `make start ENV=beta` | Postgres + Tracker in Docker; Backend + Vite locally (requires **Python 3.11**) | Daily development with hot reload |
| `make start ENV=prod` | All 5 services in Docker | Staging / production server |

`make start` without `ENV` defaults to **beta**.

## Project layout

```
prob-connect/
├── backend/          Hexagonal Python backend (FastAPI)
│   ├── domain/       Pure prediction logic — no I/O
│   ├── infrastructure/ Redshift, SQLite, PostgreSQL, cache adapters
│   ├── application/  Pipeline orchestration + PostgreSQL sync
│   └── api/          HTTP routes + Pydantic schemas
├── frontend/         React + Vite + TypeScript (port 5173)
├── tracker/          MongoDB Change Stream → PostgreSQL writer
├── data/             All generated data (gitignored)
│   ├── raw/          CSV outputs from each pipeline run
│   ├── cache/        Compressed Redshift query cache
│   ├── db/           SQLite prediction history
│   └── pgdata/       PostgreSQL data directory
├── docs/             Architecture and operational docs
└── scripts/          Startup and helper shell scripts
```

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the full system design.

## Common commands

| Command | What it does |
|---------|--------------|
| `make start ENV=beta` | Boot beta environment from zero |
| `make start ENV=prod` | Boot production environment from zero |
| `make down` | Stop all Docker services |
| `make pipeline` | Run prediction pipeline now (requires prod Docker backend) |
| `make climate-sync` | Sync yesterday's rain data for all H3 hexagons |
| `make climate-forecast` | Sync 7-day rain forecast and recompute rain-adjusted predictions |
| `make logs` | Tail all container logs |
| `make backup-db` | Backup SQLite prediction history |

See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) for server setup and maintenance.

## Pipeline schedule

The scheduler runs automatically at **06:00, 12:00, 18:00 Venezuela time** (UTC-4).  
Each run produces fresh 5-day forecasts for all ECR drivers and syncs results to PostgreSQL.

To run manually: `make pipeline`

## Environment variables

Copy `.env.example` to `.env` and fill in:
- `REDSHIFT_*` — connection credentials for the Ridery data warehouse
- `BRAZE_API_KEY` / `BRAZE_ENDPOINT` — push notification sending
- `MONGODB_URI` — MongoDB cluster for the live tracker
- `POSTGRES_PASSWORD` — local PostgreSQL password

See [docs/SECURITY.md](docs/SECURITY.md) for secret management rules.
