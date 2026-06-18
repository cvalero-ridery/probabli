# Application Layer

Orchestrates domain services and infrastructure adapters. Contains the use-case implementations: running the pipeline, exporting data, and syncing to PostgreSQL.

## Rules

- May import from both `domain` and `infrastructure`.
- No HTTP concerns (no FastAPI, no request/response objects).
- No business logic — only orchestration.

## Modules

| Module | Description |
|--------|-------------|
| `run_pipeline.py` | Main pipeline runner. Orchestrates the 5-phase prediction pipeline. |
| `export_service.py` | Writes CSVs and JS data blob from prediction rows. |
| `sync_postgres.py` | Syncs `dim_drivers` (mongo_id backfill) and `predictions_current` to PostgreSQL. |

## Pipeline phases

`run_pipeline.py` executes these phases in order:

1. **Historical base** — Full-year Redshift data (cached once per day via pickle+gzip)
2. **Recency correction** — Last N days weighted N× vs historical baseline
3. **5-day forecast** — Probability per (driver, date, hour) with rolling/tenure/activity adjustments
4. **Export** — Raw CSV, summary CSV, JS data blob, SQLite history
5. **PostgreSQL sync** — Upsert `dim_drivers` and `predictions_current`

## Running

Inside the Docker backend container (production):

```bash
make pipeline                  # normal run (uses cache)
make pipeline-force            # skip cache, re-query Redshift
make sync-mongo-ids            # backfill mongo_id in dim_drivers only
```

Direct invocation:

```bash
python -m application.run_pipeline
python -m application.run_pipeline --force-refresh
python -m application.run_pipeline --today 2026-06-01
```

## Scheduler

In production, the **scheduler** Docker service runs this pipeline automatically at 06:00, 12:00, and 18:00 Venezuela time (UTC-4). It uses the same backend image with a cron override.
