-- ─────────────────────────────────────────────────────────────
--  Migration 007 — Climate forecast + rain-adjusted predictions
--  Additive only; safe to run multiple times (IF NOT EXISTS).
-- ─────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS climate_forecast (
    h3_index                  VARCHAR(16)  NOT NULL REFERENCES dim_climate_hexagons(h3_index),
    observed_at_utc             TIMESTAMPTZ  NOT NULL,
    rain                      REAL,
    precipitation             REAL,
    precipitation_probability REAL CHECK (
        precipitation_probability IS NULL
        OR precipitation_probability BETWEEN 0 AND 1
    ),
    fetched_at                TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    PRIMARY KEY (h3_index, observed_at_utc)
);

COMMENT ON TABLE climate_forecast IS
  'Forward-looking hourly rain forecast per H3 cell (Open-Meteo /v1/forecast, 7 days). '
  'Refreshed hourly by climate-sync. observed_at_utc is UTC.';

CREATE INDEX IF NOT EXISTS idx_climate_forecast_observed
    ON climate_forecast (observed_at_utc);

CREATE INDEX IF NOT EXISTS idx_climate_forecast_fetched
    ON climate_forecast (fetched_at DESC);

ALTER TABLE predictions_current
    ADD COLUMN IF NOT EXISTS probability_rain_adjusted REAL;

COMMENT ON COLUMN predictions_current.probability_rain_adjusted IS
  'probability_connected adjusted for forecast rain (Caracas drivers with rain_sensitivity). '
  'Recomputed hourly by climate-sync. NULL until first recompute.';

ALTER TABLE predictions_history
    ADD COLUMN IF NOT EXISTS probability_rain_adjusted REAL;
