# Architecture — prob-connect

## System overview

prob-connect is a **driver connectivity prediction system** for Ridery's ECR fleet. It answers the question: *"What is the probability that driver X will be connected at hour H on day D?"*

The system uses historical Redshift data to compute Bayesian probability estimates, applies recency corrections, and serves results through a REST API consumed by a React dashboard.

## Hexagonal architecture

The backend follows the **Ports & Adapters** (hexagonal) pattern. The rule is simple: the domain never imports from infrastructure or application. All communication goes through abstract interfaces (ports).

```
┌─────────────────────────────────────────────────────────┐
│  DOMAIN  (backend/domain/)                              │
│                                                         │
│  Pure Python — no I/O, no DB, no env vars               │
│                                                         │
│  models/        domain entities and value objects       │
│  ├── DayContext   date classification (holiday/normal)  │
│  ├── Driver       ECR driver entity                     │
│  └── Prediction   probability result value object       │
│                                                         │
│  services/      pure business logic                     │
│  ├── prediction_engine.py   probability computation     │
│  └── calendar_service.py    Venezuelan calendar         │
│                                                         │
│  ports/         abstract interfaces (ABCs)              │
│  ├── DriverRepository   fetch raw connection data       │
│  └── PredictionStore    persist prediction history      │
└──────────────┬──────────────────────────────────────────┘
               │  only imports go upward →
┌──────────────▼──────────────────────────────────────────┐
│  INFRASTRUCTURE  (backend/infrastructure/)              │
│                                                         │
│  Implements domain ports — CAN do I/O                   │
│                                                         │
│  config/                                                │
│  ├── settings.py         reads .env via pydantic        │
│  └── pipeline_params.py  tuning constants               │
│                                                         │
│  database/                                              │
│  ├── redshift_adapter.py  implements DriverRepository   │
│  └── sqlite_adapter.py    implements PredictionStore    │
│                                                         │
│  cache/                                                 │
│  └── pickle_cache.py      gzip+pickle Redshift cache    │
└──────────────┬──────────────────────────────────────────┘
               │
┌──────────────▼──────────────────────────────────────────┐
│  APPLICATION  (backend/application/)                    │
│                                                         │
│  Orchestrates domain + infrastructure.                  │
│  No HTTP concerns — just the pipeline flow.             │
│                                                         │
│  run_pipeline.py     4-phase pipeline orchestrator      │
│  export_service.py   writes CSV + JS output files       │
└──────────────┬──────────────────────────────────────────┘
               │
┌──────────────▼──────────────────────────────────────────┐
│  API  (backend/api/)                                    │
│                                                         │
│  HTTP layer — FastAPI + Pydantic                        │
│                                                         │
│  routes/health.py        GET /health                    │
│  routes/predictions.py   GET /api/predictions           │
│  routes/drivers.py       GET /api/drivers               │
│  routes/push.py          POST /api/push (Braze proxy)   │
│  schemas/prediction.py   request/response models        │
└─────────────────────────────────────────────────────────┘
```

## Data flow

```
Amazon Redshift
      │  driver_connection_times_totals
      │  (provider_id, date, hour_0..hour_23)
      ▼
RedshiftAdapter.fetch_daily_rows()
      │
      ▼
PickleCache (data/cache/)
      │  cache hit → skip Redshift for historical window
      ▼
prediction_engine.build_counts()    ← Phase 1: historical base
prediction_engine.blend_counts()    ← Phase 2: recency correction
prediction_engine.generate_forecast() ← Phase 3: 5-day projection
prediction_engine.apply_*()          ← Phase 3b: rolling/tenure/activity
      │
      ├── ExportService.write_raw_csv()     → data/raw/*.csv
      ├── ExportService.write_summary_csv() → data/raw/*.csv
      └── SQLiteAdapter.save_run()          → data/db/predictions_history.db
      │
      ▼
FastAPI reads latest CSV → serves JSON → React frontend
```

## Docker topology

```
Host machine
├── :5173  ──→  frontend (nginx)  ──→  proxies /api to backend
├── :8000  ──→  backend (uvicorn)
├── :5433  ──→  postgres (PostgreSQL 16)
│
├── scheduler (same image as backend)
│   └──→ cron: python -m application.run_pipeline  (3× per day)
│
├── tracker
│   └──→ MongoDB Change Stream → PostgreSQL (live locations)
│
└── data/  (bind mount, shared with backend + scheduler)
```

### The 5 services

| Service | Image | Port | Responsibility |
|---------|-------|------|----------------|
| `backend` | `backend/Dockerfile` | 8000 | FastAPI REST API |
| `frontend` | `frontend/Dockerfile` | 5173 | React dashboard (nginx serves Vite build) |
| `scheduler` | `backend/Dockerfile` | — | Cron-triggered prediction pipeline |
| `tracker` | `tracker/Dockerfile` | — | MongoDB → PostgreSQL live sync |
| `postgres` | `postgres:16-alpine` | 5433 | Persistent relational store |

Start everything with `make start ENV=prod`. For local development with hot reload, use `make start ENV=beta` (Postgres + Tracker in Docker; backend + Vite on :5173 locally).

## Key design decisions

| Decision | Rationale |
|---|---|
| FastAPI | Async, auto-generates OpenAPI docs at `/docs` |
| React Query | Server state only — no Redux needed for this use case |
| CSV as API data source | Avoids loading 166MB SQLite on every API request; CSVs are small and fast |
| SQLite history DB | No infra overhead; 166MB is manageable for calibration/ML training |
| Bind mount (not Docker volume) | Data visible on host for easy backup and inspection |
| Pickle + gzip cache | Avoids 60-second Redshift query on every non-first daily run |
| pydantic-settings | Type-safe .env loading with automatic validation |
