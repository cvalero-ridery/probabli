-- ─────────────────────────────────────────────────────────────
--  Migration 006 — Driver city + rain sensitivity columns
--  Additive only; safe to run multiple times (IF NOT EXISTS).
--  Applied automatically via docker-entrypoint-initdb.d/ or manually.
-- ─────────────────────────────────────────────────────────────

ALTER TABLE dim_drivers
    ADD COLUMN IF NOT EXISTS city                    VARCHAR(64)  NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS city_source             VARCHAR(16)  NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS rain_sensitivity        REAL,
    ADD COLUMN IF NOT EXISTS rain_sensitivity_samples INTEGER     NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS rain_sensitivity_updated_at TIMESTAMPTZ;

COMMENT ON COLUMN dim_drivers.city IS
  'City the driver operates in (e.g. ''caracas''). Sourced from Redshift providers or MongoDB.';

COMMENT ON COLUMN dim_drivers.city_source IS
  'Origin of the city value: ''redshift'' (authoritative) or ''mongo'' (fallback).';

COMMENT ON COLUMN dim_drivers.rain_sensitivity IS
  'Caracas drivers only. rate_rainy_connected - rate_dry_connected over historical window. '
  'Negative = rain suppresses connection. NULL = non-Caracas driver or insufficient rain samples.';

COMMENT ON COLUMN dim_drivers.rain_sensitivity_samples IS
  'min(rainy_slots, dry_slots) used to compute rain_sensitivity. 0 = not yet computed.';

COMMENT ON COLUMN dim_drivers.rain_sensitivity_updated_at IS
  'Timestamp of the last rain_sensitivity computation.';

CREATE INDEX IF NOT EXISTS idx_dim_drivers_city
    ON dim_drivers (city)
    WHERE city != '';
