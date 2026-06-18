# Domain — Prediction Logic

## What the system predicts

For each ECR driver, for each hour of the day (0–23), for each of the next 5 days (including today), the system computes a number between 0 and 1 representing **the probability that the driver will be connected during that specific hour**.

Example: `driver 4821 · Thursday · 17:00 → 0.68` means that historically this driver connects at 5 PM on Thursdays 68% of the time.

---

## Phase 1 — Historical base

### Data source

The `driver_connection_times_totals` table in Redshift has one row per driver per day, with 24 binary columns (`hour_0` … `hour_23`) indicating whether the driver was connected for at least one minute during that hour.

The historical window spans from January 1st of the current year to 3 days before today.

### Raw counts

For each `(driver, weekday, day_context, hour)` combination, the system counts how many historical days the driver was connected. The denominator is the total number of days of that type that existed in the period, regardless of whether the driver was active.

```
P_base = days_connected / total_days_of_type
```

### Day context buckets

Not all days are equivalent. Each date is classified into one of these contexts (priority order):

| Context | Description |
|---|---|
| `holiday` | Venezuelan national holiday |
| `banking_holiday` | Banking holiday (financial activity stops) |
| `post_quincena` | 5 days after the 1st or 15th of the month (Ridery pay days) |
| `normal` | Any other day |

A normal Wednesday and a post-quincena Wednesday have different probabilities for the same driver, because connection behavior changes right after pay day.

If a context has fewer than 3 historical days (e.g. only 2 holidays in the window), the system falls back to the next more general context to avoid noisy estimates.

---

## Phase 2 — Recency correction (Bayesian blend)

The annual historical base captures stable patterns but misses recent behavioral shifts (vacation, schedule change, increased activity). To address this, the last 3 days are used as a high-weight correction.

### Blend formula (pseudo-count Bayesian)

```
blended_count = hist_count + RECENCY_WEIGHT × recent_count
blended_days  = hist_days  + RECENCY_WEIGHT × recent_days

P_base = blended_count / blended_days
```

Each recent day counts as if it were `RECENCY_WEIGHT = 5` historical days. This gives more influence to the last 3 days without discarding the full-year pattern.

---

## Phase 3 — Behavioral adjustments

Three additional corrections are applied after the base probability is computed:

### 3.1 Rolling blend (hourly momentum)

The actual connection rate of the last 14 days is computed for each `(driver, hour)` pair, ignoring weekday. This captures whether the driver is in a high or low activity period regardless of day context.

```
P = 0.75 × P_base  +  0.25 × rolling_rate_14d
```

### 3.2 Tenure adjustment

A driver with only 5 days of history generates very noisy estimates (one observation can yield P=1.0 or P=0.0). Drivers with fewer than **21 days** of active history are blended with the active group average:

```
w = min(1.0, history_days / 21)

P = w × P_individual  +  (1 - w) × P_group_average
```

A new driver (w=0) gets the group average. One with 21+ days (w=1) uses their full individual profile.

### 3.3 Activity multiplier

The system evaluates how many of the last 14 days the driver was active and applies a confidence multiplier:

| Status | Criterion | Multiplier |
|---|---|---|
| **Active** | ≥ 4 days connected in last 14 | × 1.00 |
| **Drifting** | 1–3 days connected in last 14 | × 0.55 |
| **Inactive** | 0 days connected in last 14 | × 0.15 |

An inactive driver may have an excellent historical profile, but if they haven't connected in two weeks, their real probability is reduced sharply. The 0.15 multiplier doesn't zero it out — it leaves open the possibility they return.

---

## Final probability

```
P1 = 0.75 × P_base + 0.25 × rolling_14d           (momentum)
P2 = w × P1 + (1 - w) × active_group_avg           (tenure)
P_final = P2 × activity_multiplier                  (activity state)
```

Both `probability_base` (before adjustments) and `probability_connected` (final) are saved in the CSV and the API, so each correction's impact can be audited.

---

## Shift block classification

Each driver is assigned to a shift block based on which hours have the highest average probability:

| Block | Hours |
|---|---|
| Dawn | 0 – 5 |
| Morning | 6 – 10 |
| Midday | 11 – 14 |
| Afternoon | 15 – 19 |
| Night | 20 – 23 |

If the driver's overall average probability (sum of 24 hours / 24) is below 0.02, they are classified as **Undetermined** — no meaningful activity pattern in the period.

---

## 5-day projection

The pipeline always projects **today + 4 calendar days**. Each date gets the correct context (holiday, post-quincena, normal) and uses the probability for the corresponding weekday. If the pipeline runs 3 times in a day, overlapping days are recomputed with the most recent data.

---

## Cache and performance

The annual historical window (~60 seconds to query) is saved to disk as a compressed pickle file (`data/cache/hist_{date}_v3.pkl.gz`). Subsequent runs on the same day load it in ~1 second. Only the last 3 days are re-queried from Redshift on each run.

The cache is automatically invalidated at midnight (the date is part of the filename).

---

## Prediction history

Each pipeline run saves to SQLite (`data/db/predictions_history.db`) the predicted probability per `(driver, date, hour)`. When real connection data is added in the future:

1. **Calibration** — verify that P=0.7 actually occurs 70% of the time.
2. **ML training** — LightGBM or similar can learn which features best predict real connection.
3. **Push impact measurement** — cross `push_notifications` with `predictions` and actuals to measure whether a notification increased connection probability in the target hour.

---

## Tunable parameters (`infrastructure/config/pipeline_params.py`)

| Parameter | Default | Effect |
|---|---|---|
| `recency_window_days` | 3 | Days of recent data used for correction |
| `recency_weight` | 5 | Weight of each recent day vs historical |
| `activity_window_days` | 14 | Window for activity status classification |
| `activity_threshold_active` | 4 | Minimum days to be "active" |
| `confidence_active` | 1.00 | Active driver multiplier |
| `confidence_drifting` | 0.55 | Drifting driver multiplier |
| `confidence_inactive` | 0.15 | Inactive driver multiplier |
| `rolling_blend_weight` | 0.25 | Weight of rolling 14d in final blend |
| `tenure_min_days` | 21 | Days of history for full individual confidence |
| `min_bucket_days` | 3 | Minimum historical days in a context bucket |
| `forecast_days` | 5 | Days to project (includes today) |
| `rain_mm_threshold` | 0.0 | mm of avg rain above which a city-hour is "rainy" (Caracas only) |
| `min_rain_samples` | 20 | Min rainy (and dry) slots required to compute rain sensitivity |

---

## Rain sensitivity (Caracas drivers only)

For drivers whose city is resolved as **Caracas**, the pipeline computes a `rain_sensitivity` diagnostic after the main probability calculation. This is stored in `dim_drivers` and used to adjust predictions via `probability_rain_adjusted` (see below). The rain-free base remains in `probability_connected`.

### Rain-adjusted probability (hourly)

The `climate-sync` service fetches a 7-day forward forecast hourly from Open-Meteo `/v1/forecast` into `climate_forecast`. For each Caracas driver with a non-null `rain_sensitivity`, the system recomputes:

```
probability_rain_adjusted = clamp01(
    probability_connected + rain_sensitivity × avg_pop
)
```

Where `avg_pop` is the city-wide average `precipitation_probability` (0–1) across all 42 H3 hexagons for that Caracas local `(date, hour)`. Drivers outside Caracas or without sensitivity get `probability_rain_adjusted = probability_connected`.

Recompute runs at the end of the hourly forecast job and after each pipeline run.

### Data sources

- **Historical climate**: `climate_historical` + `dim_climate_hexagons` (rain sensitivity computation)
- **Forecast climate**: `climate_forecast` + `dim_climate_hexagons` (rain-adjusted predictions + map)
- **City source**: Redshift `providers.city` (authoritative, lowercase-normalised). MongoDB tracker `city` field is used as a fallback when Redshift has no value.

### Formula

```
rate_rainy = connected_rainy_slots / total_rainy_slots
rate_dry   = connected_dry_slots   / total_dry_slots

rain_sensitivity = rate_rainy - rate_dry
```

| Value | Interpretation |
|---|---|
| Positive | Driver connects **more** during rain (shelter-seeker demand) |
| Zero / near-zero | Rain has no consistent effect |
| Negative | Driver connects **less** during rain (rain aversion) |

A slot is classified as **rainy** when the city-wide average `rain` exceeds `rain_mm_threshold` (default 0.0 mm, i.e. any non-zero rain). Drivers with fewer than `min_rain_samples` rainy or dry slots receive `rain_sensitivity = NULL` to flag insufficient data.

### Where it surfaces

- `dim_drivers.rain_sensitivity` / `rain_sensitivity_samples` / `rain_sensitivity_updated_at` (PostgreSQL)
- `city` and `rain_sensitivity` columns in `ecr_driver_forecast_raw_*.csv`
- `driver_activity[pid].rain_sensitivity` in the JS blob (`ecr_driver_weekly_profile_data.js`)
- `/api/predictions` and `/api/drivers` API responses (optional `city`, `rain_sensitivity`, and `probability_rain_adjusted` fields)
- Dashboard rain KPI card and `/rain` hexagon map (frontend)

---

## Live driver connection status

The tracker syncs three boolean fields from MongoDB `providers` into PostgreSQL (`driver_location_current`). The frontend and operations team derive a single **operational status** from them:

| `is_active` | `is_approved` | `is_available` | `is_trip` | Status | Map pin |
|---|---|---|---|---|---|
| 1 | 1 | 1 | * | **Está esperando viaje** — connected, approved, free to accept a trip | Green |
| 1 | 1 | 0 | non-empty array | **Está en viaje** — connected, approved, currently on a trip | Blue |
| 0 | * | * | * | **No está conectado** — driver is offline | Gray |

Any other combination (e.g. `is_active=1` but `is_approved=0`) is treated as disconnected.

Implementation: `frontend/src/lib/driverConnectionStatus.ts` (`getDriverConnectionStatus`).

Stale GPS signal (>5 minutes without events) is shown as a **red** pin overlay regardless of business status. Use the map filters on `/connections` to show/hide each category.

**Timezone:** MongoDB events are UTC. Prediction hours and `driver_connections` use **America/Caracas** (UTC−4). The history API buckets by `recorded_at` in Caracas time so registro real aligns with the forecast grid.
