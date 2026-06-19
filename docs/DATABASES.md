# Databases

`prob-connect` reads from and writes to three databases, each with a distinct role:

| Database | Role | Access | Owned by |
|---|---|---|---|
| **PostgreSQL** | Primary operational store. Holds the full domain model: drivers, predictions, connection actuals, live positions, climate, push log. The API reads exclusively from here. | Read **and** write | This project |
| **Amazon Redshift** | External analytics warehouse (Ridery). Read-only source of historical driver connection data and driver master attributes. | Read-only | Ridery (external) |
| **MongoDB** | External operational DB (Ridery). Read-only source of real-time driver state (location, activity) and car-rental assignments, consumed via Change Streams. | Read-only | Ridery (external) |

Data flows **into** PostgreSQL from both Redshift (daily batch backfill) and MongoDB (real-time streaming). Redshift and MongoDB are never written to by this project — they are upstream systems. Only the subsets of Redshift and MongoDB that this project actually queries are documented below.

---

## 1. PostgreSQL — primary store

PostgreSQL is the single source of truth for the application. The FastAPI backend reads only from PostgreSQL; the pipeline, the climate sync, and the live tracker all write to it. The schema is created on first container start from `backend/db/001_schema.sql`, then evolved by additive migrations `002`–`011`.

Connection: `DATABASE_URL` (asyncpg for the API) and `DATABASE_URL_SYNC` (psycopg2 for the pipeline and tracker).

### Dimension tables

#### `dim_drivers`
Driver master record. One row per driver. Populated by the pipeline (from Redshift) and enriched by the tracker (from MongoDB).

| Column | Type | Description |
|---|---|---|
| `provider_id` | integer (PK) | Ridery internal driver ID |
| `mongo_id` | varchar(64) | MongoDB external ID (used by Braze for push targeting) |
| `is_ecr` | boolean | Whether the driver is an ECR (rental-car) driver |
| `first_seen_date` / `last_seen_date` | date | Activity window bounds |
| `is_active` | boolean | Whether the driver is currently active |
| `city` | varchar(64) | Operating city, lowercase (e.g. `caracas`). |
| `city_source` | varchar(16) | `'redshift'` (authoritative) or `'mongo'` (fallback, fills gaps only) |
| `rain_sensitivity` | real | Caracas drivers only. `rate_rainy − rate_dry`. Negative = rain suppresses connection. `NULL` if non-Caracas or insufficient samples |
| `rain_sensitivity_samples` | integer | `min(rainy_slots, dry_slots)` used to compute sensitivity |
| `rain_sensitivity_updated_at` | timestamptz | Last sensitivity computation time |
| `created_at` / `updated_at` | timestamptz | Row audit timestamps |

City precedence: **Redshift `providers.city`** always wins; **MongoDB `city`** only fills gaps.

#### `dim_calendar`
Pre-computed Venezuelan day contexts, one row per date. Seeded by `backend/db/002_seed_calendar.py`.

| Column | Type | Description |
|---|---|---|
| `date` | date (PK) | Calendar date |
| `weekday_num` | smallint | Day of week (0=Sunday, Venezuelan convention) |
| `weekday_name` | varchar(16) | Day name |
| `context_bucket` | varchar(32) | `holiday` / `banking_holiday` / `post_quincena` / `normal` |
| `is_holiday` | boolean | National holiday |
| `is_banking_holiday` | boolean | Banking holiday (non-national) |
| `is_post_quincena` | boolean | Within 5 days of payday (1st/15th) |

#### `dim_climate_hexagons`
H3 grid cells for climate observations over the Caracas metro area (~42 cells). Added in migration `005`.

| Column | Type | Description |
|---|---|---|
| `h3_index` | varchar(16) (PK) | H3 cell index |
| `point_index` | smallint | Internal grid point number |
| `latitude` / `longitude` | double precision | Cell center coordinates |
| `latitude_api` / `longitude_api` | double precision | Coordinates used when querying the weather API |
| `city` | varchar(32) | City the cell belongs to (default `caracas`) |

### Prediction tables

#### `predictions_current`
Latest prediction per `(driver, date, hour)`. **Primary read table for the API.** UPSERTed on every pipeline run; always ~`drivers × forecast_days × 24` rows.

| Column | Type | Description |
|---|---|---|
| `provider_id` | integer (FK → dim_drivers) | Driver |
| `forecast_date` | date | Projected date |
| `hour_of_day` | smallint (0–23) | Hour |
| `run_id` / `run_timestamp` | varchar / timestamptz | Pipeline run that produced the row |
| `probability_base` | real (0–1) | Probability before contextual adjustments |
| `probability_connected` | real (0–1) | Final pipeline probability |
| `probability_rain_adjusted` | real | `probability_connected` adjusted for forecast rain (recomputed hourly). NULL until first recompute (migration 007) |
| `probability_live_adjusted` | real | Probability adjusted from live connection signal (recomputed every 15 min for today). NULL when not applicable (migration 008) |
| `live_adjusted_at` | timestamptz | When the live adjustment was last computed |
| `activity_state` | varchar(16) | `active` / `drifting` / `inactive` |
| `activity_confidence` | real | Confidence in the activity state |
| `days_active_14d` | smallint | Active days in the last 14 |
| `driver_tenure_days` | integer | Days since the driver first appeared |
| `context_bucket` / `used_bucket` | varchar(32) | Day context bucket and the one actually used (fallback may differ) |

Primary key: `(provider_id, forecast_date, hour_of_day)`. The API serves the best available probability via `COALESCE(probability_live_adjusted, probability_rain_adjusted, probability_connected)`.

#### `predictions_history`
Append-only log of every prediction from every run, for calibration/ML. Same columns as `predictions_current` plus `run_date`. **Range-partitioned by `run_date`** (weekly partitions).

#### `fact_pipeline_runs`
One row of metadata per pipeline execution: `run_id` (PK), `run_timestamp`, historical/recent window bounds, `recency_weight`, `driver_count`, forecast window, `duration_seconds`, `cache_hit`.

### Connection-actuals tables

#### `driver_connections`
Per-`(driver, date, hour)` connection observations, used for calibration and as input to the live/inference models. **Range-partitioned by `connection_date`.** Multiple rows per hour may exist (one per source).

| Column | Type | Description |
|---|---|---|
| `provider_id` | integer (FK) | Driver |
| `connection_date` | date | Caracas date |
| `hour_of_day` | smallint (0–23) | Caracas hour |
| `connected` | boolean | Whether the driver was connected during the hour |
| `source` | varchar(32) | Origin of the observation (see precedence below) |
| `recorded_at` | timestamptz | When the row was written |

Primary key: `(connection_date, provider_id, hour_of_day, source)`. Source precedence (most → least authoritative): `redshift` → `change_stream` → `hourly_snapshot` → `reconciliation` → `bootstrap_snapshot` → `inferred`.

#### `driver_state_changes`
Immutable log of `is_active` / `is_approved` / `is_available` changes streamed from MongoDB. Written immediately (low volume, high model value). **Range-partitioned by `changed_at`.**

| Column | Type | Description |
|---|---|---|
| `id` | bigserial | Row ID (part of PK) |
| `provider_id` | integer (FK) | Driver |
| `changed_at` | timestamptz | When the change was observed |
| `cluster_time` | timestamptz | MongoDB oplog cluster time |
| `field_name` | varchar(32) | `is_active` / `is_approved` / `is_available` |
| `new_value` | smallint | New value of the field |
| `operation_type` | varchar(16) | MongoDB op type (`update` / `replace`) |
| `resume_token` | text | Change-stream resume token at the time of the event |

### Live tracking tables

#### `driver_location_current`
Latest position and state per driver — one row per driver. UPSERTed in batches (~every 30s) by the tracker from MongoDB. Source for the live map.

| Column | Type | Description |
|---|---|---|
| `provider_id` | integer (PK, FK) | Driver |
| `mongo_id` | varchar(64) | MongoDB ObjectId |
| `lat` / `lng` | double precision | Last known coordinates |
| `is_active` / `is_approved` / `is_available` | smallint | Live state flags |
| `is_trip` | jsonb | Active-trip array mirrored from MongoDB `providers.is_trip` (migration 009) |
| `location_updated_time` | timestamptz | MongoDB location timestamp |
| `last_event_at` | timestamptz | When the last event was captured |
| `updated_at` | timestamptz | Row write time |

#### `car_rentals_status`
Live car-assignment status mirrored from MongoDB `car_rentals` (migration 011). One row per rental document. Used to gate driver eligibility (`status = 1`).

| Column | Type | Description |
|---|---|---|
| `rental_id` | varchar(64) (PK) | MongoDB `_id` of the rental document |
| `driver_unique_id` | integer | Assigned driver (`driver.unique_id`) |
| `status` | smallint | Rental status (1 = active assignment) |
| `cluster_time` | timestamptz | MongoDB oplog cluster time |
| `updated_at` | timestamptz | Row write time |

### Climate tables

#### `climate_historical`
Hourly observed rain per H3 cell (migration 005). Used to compute `rain_sensitivity`.

| Column | Type | Description |
|---|---|---|
| `h3_index` | varchar(16) (FK → dim_climate_hexagons) | Cell |
| `observed_at_utc` | timestamptz | Observation hour (UTC) |
| `rain` | real | Rain (mm) |
| `precipitation` | real | Total precipitation (mm) |
| `precipitation_probability` | real (0–1) | Precipitation probability |

Primary key: `(h3_index, observed_at_utc)`.

#### `climate_forecast`
Forward-looking hourly rain forecast per H3 cell (migration 007). Refreshed hourly by `climate-sync` from Open-Meteo. Drives `probability_rain_adjusted`.

| Column | Type | Description |
|---|---|---|
| `h3_index` | varchar(16) (FK) | Cell |
| `observed_at_utc` | timestamptz | Forecast hour (UTC) |
| `rain` | real | Rain (mm) |
| `precipitation` | real | Total precipitation (mm) |
| `precipitation_probability` | real (0–1) | Precipitation probability |
| `fetched_at` | timestamptz | When the snapshot row was refreshed |

Primary key: `(h3_index, observed_at_utc)`.

### Push log

#### `fact_push_notifications`
Log of every push notification sent from the frontend.

| Column | Type | Description |
|---|---|---|
| `notification_id` | bigserial (PK) | Auto-increment |
| `sent_at` | timestamptz | Send time |
| `target_date` / `target_hour` | date / smallint | Forecast slot targeted |
| `provider_id` | integer (FK) | Driver |
| `mongo_id` | varchar(64) | Braze external user ID |
| `run_id` | varchar(32) | Originating prediction run |
| `predicted_prob` | real | Predicted probability at send time |
| `title` / `alert_text` | text | Push content |

### Views and materialized view

| Object | Type | Purpose |
|---|---|---|
| `v_live_drivers` | view | Active+approved drivers with a recent fix (`< 5 min` = fresh); adds `seconds_since_update` and `is_stale`. Source for the live map endpoint. |
| `v_driver_connections_resolved` | view | One resolved row per `(driver, date, hour)`. Aggregates `driver_connections` with `bool_or(connected)` and picks the most authoritative source (Redshift preferred). |
| `v_calibration` | view | Predicted-bucket vs. actual-rate using resolved actuals — for calibration analysis. |
| `v_push_impact` | view | Per `(target_date, target_hour)`: drivers notified, avg predicted prob, avg actual connection rate. |
| `mv_fleet_summary` | materialized view | Fleet aggregates per `(forecast_date, hour_of_day, context_bucket)`: driver count, avg/sum of best-available probability, active/drifting/inactive counts. Refreshed after each pipeline run. |

---

## 2. Amazon Redshift — read-only external warehouse

Redshift is Ridery's analytics warehouse. This project connects with read-only credentials (`REDSHIFT_*` env vars) via psycopg2, with a 30s connect timeout and a 5-minute statement timeout. Only **two tables** in the `public` schema are queried, and only the columns listed below are used.

Implementation: `backend/infrastructure/database/redshift_adapter.py`. Consumers: the daily pipeline (`sync_postgres.py`) and the connection backfill (`sync_connections_redshift.py`).

### `public.driver_connection_times_totals`
Per-`(driver, day)` connection minutes, with one column per hour of the day.

| Column used | Description |
|---|---|
| `provider_id` | Driver ID — joined to `providers.id` |
| `created_at_vzla` | Observation timestamp in Venezuela time; cast to date for bucketing |
| `hour_0` … `hour_23` | Connection minutes for each hour. The query reduces these to a binary connected flag: `MAX(CASE WHEN COALESCE(hour_N, 0) > 0 THEN 1 ELSE 0 END)` |

### `public.providers`
Driver master data. Joined to `driver_connection_times_totals` to filter to ECR drivers and attach attributes.

| Column used | Description |
|---|---|
| `id` | Driver ID — join key (`= dctt.provider_id`) |
| `mongo_id` | MongoDB external ID, copied into `dim_drivers.mongo_id` |
| `is_ecr` | Filter (`WHERE p.is_ecr = TRUE`) — only ECR drivers are extracted |
| `city` | Lowercased into `dim_drivers.city` with `city_source = 'redshift'` (authoritative) |

### What Redshift is used for

- **Daily connection backfill** (`sync_connections_redshift.py`, ~09:00 VET): pulls the rolling last 72h, derives per-hour connected flags, and upserts into `driver_connections` with `source = 'redshift'` (the most authoritative source).
- **Driver / mongo_id sync** (`sync_postgres.py`): extracts `provider_id`, `mongo_id`, `is_ecr`, and `city` to populate `dim_drivers`. Historical extracts are cached as compressed pickles (`data/cache/hist_*.pkl.gz`) to avoid repeated full-year queries.

The extraction returns one row per `(ECR driver, date)` with 24 binary hour flags, aggregated server-side with `GROUP BY provider_id, created_at_vzla::date`.

---

## 3. MongoDB — read-only external operational DB

MongoDB is Ridery's live operational database. The **tracker** service (`tracker/`) connects with `MONGODB_URI` via pymongo and consumes data through **Change Streams** plus a startup bootstrap snapshot. The project only reads; it never writes to MongoDB. Database: `MONGODB_DATABASE` (default `ridery`). Only **two collections** are used, and only the fields listed below are read.

### Collection `providers` (`MONGODB_COLLECTION`, default `providers`)
Live driver documents. Watched for `update`/`replace` operations on the tracked fields; also bootstrap-queried on startup. Drivers are matched against `dim_drivers` (by `unique_id`, falling back to `_id` ↔ `mongo_id`).

| Field used | Description | Lands in |
|---|---|---|
| `unique_id` | Ridery driver ID (matched to `provider_id`) | `dim_drivers.provider_id` |
| `_id` | Mongo ObjectId | `dim_drivers.mongo_id`, `driver_location_current.mongo_id` |
| `is_active` | Driver is online/connected | `driver_location_current`, `driver_state_changes`, derived `connected` flag |
| `is_approved` | Driver is approved to operate | `driver_location_current`, `driver_state_changes` |
| `is_available` | Driver is available for trips | `driver_location_current`, `driver_state_changes` |
| `is_trip` | Active-trip indicator (array) | `driver_location_current.is_trip` (JSONB) |
| `providerLocation` | Coordinates stored as `[lat, lng]` | `driver_location_current.lat` / `.lng` |
| `location_updated_time` | Location timestamp | `driver_location_current.location_updated_time` |
| `city` | Operating city | `dim_drivers.city` (only fills gaps; `city_source = 'mongo'`) |

A server-side aggregation pipeline filters the stream to changes touching `is_active`, `is_approved`, `is_available`, `is_trip`, or `providerLocation`, reducing network traffic.

### Collection `car_rentals` (`MONGODB_CAR_RENTALS_COLLECTION`, default `car_rentals`)
Car-rental assignment documents. Watched for `insert`/`update`/`replace`/`delete`; also bootstrap-queried on startup. Used to determine which drivers currently have an active car assignment.

| Field used | Description | Lands in |
|---|---|---|
| `_id` | Rental document ID | `car_rentals_status.rental_id` |
| `status` | Rental status (1 = active) | `car_rentals_status.status` |
| `driver.unique_id` | Assigned driver ID | `car_rentals_status.driver_unique_id` |

### What MongoDB is used for

- **Live positions & state** (`providers` change stream → `driver_location_current`): powers the real-time map and the live connection-adjustment layer.
- **State-change audit** (`providers` change stream → `driver_state_changes`): immutable log of activity transitions, valuable input for the probability model.
- **Connection actuals** (`providers` events → `driver_connections` with `source = 'change_stream' / 'hourly_snapshot' / 'bootstrap_snapshot'`): real-time and hourly-boundary snapshots of who was connected.
- **Car-assignment gating** (`car_rentals` change stream → `car_rentals_status`): keeps the set of drivers with an active rental in sync for eligibility checks.
- **Bootstrap snapshot** on startup: `providers.find({unique_id: {$in: known}})` and `car_rentals.find({})` seed PostgreSQL so it is never empty even when no new events arrive.

Resume tokens are persisted per stream (`.resume_token_tracker.json`, `.resume_token_car_rentals.json`) so the tracker can resume exactly where it left off after a restart.
