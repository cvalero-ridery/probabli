-- ─────────────────────────────────────────────────────────────
--  Climate historical — hourly rain probability per H3 cell (Caracas)
--  Timestamps are UTC. Grid covers 42 H3 hexagons from 2025-01-01.
-- ─────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS dim_climate_hexagons (
    h3_index       VARCHAR(16)      PRIMARY KEY,
    point_index    SMALLINT         NOT NULL,
    latitude       DOUBLE PRECISION NOT NULL,
    longitude      DOUBLE PRECISION NOT NULL,
    latitude_api   DOUBLE PRECISION NOT NULL,
    longitude_api  DOUBLE PRECISION NOT NULL,
    city           VARCHAR(32)      NOT NULL DEFAULT 'caracas'
);

COMMENT ON TABLE dim_climate_hexagons IS
  'H3 grid cells for climate observations (Caracas metropolitan area).';

CREATE TABLE IF NOT EXISTS climate_historical (
    h3_index                  VARCHAR(16)  NOT NULL REFERENCES dim_climate_hexagons(h3_index),
    observed_at_utc           TIMESTAMPTZ  NOT NULL,
    rain                      REAL,
    precipitation             REAL,
    precipitation_probability REAL CHECK (
        precipitation_probability IS NULL
        OR precipitation_probability BETWEEN 0 AND 1
    ),
    PRIMARY KEY (h3_index, observed_at_utc)
);

COMMENT ON TABLE climate_historical IS
  'Hourly climate readings per H3 cell. observed_at_utc is UTC. precipitation_probability is 0–1.';

CREATE INDEX IF NOT EXISTS idx_climate_historical_observed
    ON climate_historical (observed_at_utc);

CREATE INDEX IF NOT EXISTS idx_climate_historical_h3_observed
    ON climate_historical (h3_index, observed_at_utc DESC);
