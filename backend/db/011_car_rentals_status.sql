-- 011_car_rentals_status.sql — Live car assignment status from MongoDB car_rentals.
-- One row per car_rentals document; eligibility = status = 1 for driver_unique_id.

CREATE TABLE IF NOT EXISTS car_rentals_status (
    rental_id        VARCHAR(64) PRIMARY KEY,
    driver_unique_id INTEGER,
    status           SMALLINT,
    cluster_time     TIMESTAMPTZ,
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_car_rentals_status_driver
    ON car_rentals_status (driver_unique_id, status);
