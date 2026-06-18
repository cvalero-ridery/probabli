# Data Zone

All data files live in `data/`. This directory is **gitignored** — files are never committed to the repository.

## Structure

```
data/
├── raw/                          # CSV outputs from each pipeline run
│   ├── ecr_driver_forecast_raw_YYYY-MM-DD_to_YYYY-MM-DD.csv
│   └── ecr_driver_forecast_summary_YYYY-MM-DD_to_YYYY-MM-DD.csv
├── cache/                        # Compressed Redshift query cache
│   └── hist_YYYY-MM-DD_v3.pkl.gz
└── db/
    ├── predictions_history.db    # SQLite history (predictions + push log)
    └── backups/                  # Created by `make backup-db`
```

---

## Raw CSV schemas

### `ecr_driver_forecast_raw_*.csv`

One row per `(driver, forecast_date, hour)`. ~750 drivers × 5 days × 24 hours ≈ 90,000 rows per file.

| Column | Type | Description |
|---|---|---|
| `provider_id` | int | Ridery internal driver ID |
| `mongo_id` | string | MongoDB external ID (used by Braze) |
| `city` | string | Driver's city (`caracas` or empty). Sourced from Redshift / MongoDB. |
| `forecast_date` | date | Projected date (ISO format) |
| `weekday_num` | int | 0=Sunday … 6=Saturday (Venezuelan convention) |
| `weekday_name` | string | Sunday … Saturday |
| `hour_of_day` | int | 0–23 |
| `is_post_quincena` | bool | True if within 5 days of pay day (1st or 15th) |
| `is_holiday` | bool | True if Venezuelan national holiday |
| `is_banking_holiday` | bool | True if banking holiday (not national) |
| `context_bucket` | string | holiday / banking_holiday / post_quincena / normal |
| `used_bucket` | string | Bucket actually used (may differ due to fallback) |
| `probability_connected` | float | Final probability (0–1) after all adjustments |

### `ecr_driver_forecast_summary_*.csv`

One row per `(forecast_date, hour)`. Fleet-wide aggregates.

| Column | Type | Description |
|---|---|---|
| `forecast_date` | date | Projected date |
| `weekday_num` | int | Day of week |
| `weekday_name` | string | Day name |
| `hour_of_day` | int | 0–23 |
| `is_post_quincena` | bool | Day context |
| `is_holiday` | bool | Day context |
| `is_banking_holiday` | bool | Day context |
| `context_bucket` | string | Day context bucket |
| `avg_probability_connected` | float | Mean probability across all ECR drivers |
| `ecr_driver_count` | int | Number of drivers in the forecast |
| `expected_connected_drivers` | float | `avg_probability × driver_count` |

---

## PostgreSQL `dim_drivers` additions (migration 006)

New columns added to the `dim_drivers` table by `backend/db/006_driver_city.sql`:

| Column | Type | Description |
|---|---|---|
| `city` | varchar(64) | City the driver operates in (lowercase). `'caracas'` or empty. |
| `city_source` | varchar(16) | `'redshift'` (authoritative) or `'mongo'` (fallback). |
| `rain_sensitivity` | real | `rate_rainy − rate_dry` over historical window. Negative = rain suppresses connection. `NULL` if non-Caracas or insufficient data. |
| `rain_sensitivity_samples` | int | `min(rainy_slots, dry_slots)` used to compute the sensitivity. 0 = not yet computed. |
| `rain_sensitivity_updated_at` | timestamptz | Timestamp of the last sensitivity computation. |

City precedence: **Redshift `providers.city`** → **MongoDB `city`** field. The Redshift value is always written first and never overwritten by the MongoDB fallback.

---

## PostgreSQL `climate_forecast` (migration 007)

Forward-looking hourly rain forecast per H3 cell. Refreshed hourly by `climate-sync` (`sync_climate_forecast`).

| Column | Type | Description |
|---|---|---|
| `h3_index` | varchar(16) | FK to `dim_climate_hexagons` |
| `observed_at_utc` | timestamptz | Forecast hour (UTC) |
| `rain` | real | Rain mm |
| `precipitation` | real | Total precipitation mm |
| `precipitation_probability` | real | 0–1 probability |
| `fetched_at` | timestamptz | When this snapshot row was last refreshed |

Primary key: `(h3_index, observed_at_utc)`.

---

## PostgreSQL `predictions_current` rain column (migration 007)

| Column | Type | Description |
|---|---|---|
| `probability_rain_adjusted` | real | `probability_connected` adjusted for forecast rain (Caracas drivers with `rain_sensitivity`). Recomputed hourly. NULL until first recompute; defaults to `probability_connected` after pipeline upsert. |

Also mirrored on `predictions_history` for calibration.

---

## SQLite schema (`predictions_history.db`)

### `prediction_runs`

Metadata for each pipeline execution.

| Column | Type | Description |
|---|---|---|
| `run_id` | text (PK) | ISO timestamp of the run |
| `run_date` | text | Date the pipeline ran |
| `hist_start` | text | Start of historical window |
| `hist_end` | text | End of historical window |
| `recent_start` | text | Start of recency window |
| `recent_end` | text | End of recency window |
| `recency_weight` | real | Weight applied to recent days |
| `driver_count` | int | Number of drivers in this run |
| `forecast_window_start` | text | First forecast date |
| `forecast_window_end` | text | Last forecast date |

### `predictions`

One row per `(run_id, driver, forecast_date, hour)`.

| Column | Type | Description |
|---|---|---|
| `run_id` | text (FK) | Links to `prediction_runs` |
| `provider_id` | int | Driver ID |
| `forecast_date` | text | Projected date |
| `weekday_num` | int | Day of week |
| `hour_of_day` | int | 0–23 |
| `is_post_quincena` | int | 0/1 |
| `is_holiday` | int | 0/1 |
| `is_banking_holiday` | int | 0/1 |
| `context_bucket` | text | Day context |
| `used_bucket` | text | Actual bucket used |
| `probability_connected` | real | Final probability |

### `push_notifications`

Log of every push notification sent from the frontend.

| Column | Type | Description |
|---|---|---|
| `id` | int (PK) | Auto-increment |
| `sent_at` | text | ISO timestamp |
| `target_date` | text | Forecast date the push targeted |
| `target_hour` | int | Hour the push targeted |
| `provider_id` | int | Driver ID |
| `mongo_id` | text | Braze external user ID |
| `title` | text | Push title |
| `alert_text` | text | Push body |

---

## Data lifecycle

| Phase | When | What |
|---|---|---|
| Pipeline runs | 06:00, 12:00, 18:00 VET | New CSV + summary CSV written to `data/raw/` |
| Cache saved | First run of each day | `hist_YYYY-MM-DD_v3.pkl.gz` written to `data/cache/` |
| Cache invalidated | Next day | Old `.pkl.gz` deleted on next pipeline run |
| DB written | Each pipeline run | New rows appended to `predictions` table |
| DB backup | Manual / cron | `make backup-db` copies DB with timestamp |
| Old CSVs | Manual / cron | Delete files older than 30 days |

---

## Calibration queries (future use)

Once real connection data (`actuals`) is added to the DB, use these queries:

```sql
-- Calibration: does P=0.7 occur 70% of the time?
SELECT
    ROUND(p.probability_connected, 1) AS predicted_bucket,
    AVG(a.connected)                  AS actual_rate,
    COUNT(*)                          AS n
FROM predictions p
JOIN actuals a
    ON p.provider_id  = a.provider_id
    AND p.forecast_date = a.date
    AND p.hour_of_day  = a.hour
WHERE p.run_id = (SELECT run_id FROM prediction_runs ORDER BY run_date DESC LIMIT 1)
GROUP BY 1
ORDER BY 1;

-- Push impact: did notifications increase connection?
SELECT
    push.target_hour,
    AVG(p.probability_connected) AS predicted_prob,
    AVG(a.connected)             AS actual_rate,
    COUNT(*)                     AS pushes_sent
FROM push_notifications push
JOIN predictions p
    ON p.provider_id  = push.provider_id
    AND p.forecast_date = push.target_date
    AND p.hour_of_day  = push.target_hour
JOIN actuals a
    ON a.provider_id = push.provider_id
    AND a.date       = push.target_date
    AND a.hour       = push.target_hour
GROUP BY 1;
```
