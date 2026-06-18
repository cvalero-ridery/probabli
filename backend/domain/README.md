# Domain Layer

Hexagonal core of the prob-connect application. Pure Python with zero I/O.

## Rules

- No imports from `infrastructure` or `application` packages.
- No I/O of any kind (no file reads/writes, no database calls, no HTTP requests).
- Only pure Python logic and standard library types.
- All business rules live here.

## Structure

```
domain/
├── models/
│   ├── DayContext.py    Date classification (holiday / normal / weekend)
│   ├── Driver.py        ECR driver entity
│   └── Prediction.py    Probability result value object
├── ports/
│   ├── DriverRepository.py   Abstract: fetch raw connection data from warehouse
│   └── PredictionStore.py    Abstract: persist prediction history
└── services/
    ├── prediction_engine.py  Core probability algorithms
    └── calendar_service.py   Venezuelan holiday calendar
```

## Prediction engine

`prediction_engine.py` implements the core algorithms used by the pipeline:

| Function | Phase | Purpose |
|----------|-------|---------|
| `build_counts()` | 1 | Aggregate historical connection counts per (driver, day-of-week, hour) |
| `blend_counts()` | 2 | Blend historical base with recency-weighted recent data |
| `generate_forecast()` | 3 | Project 5-day probabilities from blended counts |
| `compute_activity_states()` | 3b | Classify drivers as active / inactive / dormant |
| `compute_rolling_rates()` | 3b | Rolling connection rate per driver |
| `compute_driver_tenure()` | 3b | Days since driver onboarding |
| `extract_mongo_ids()` | 5 | Map provider_id → mongo_id for PostgreSQL sync |

## Ports

Infrastructure adapters in `backend/infrastructure/` implement these interfaces:

- `DriverRepository` → `RedshiftAdapter` (Amazon Redshift via psycopg2)
- `PredictionStore` → `SQLiteAdapter` (local SQLite history DB)

The domain never knows which database backs each port.
