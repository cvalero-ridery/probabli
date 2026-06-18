-- Live connection adjustment layer (recalculated every 15 minutes for today)

ALTER TABLE predictions_current
    ADD COLUMN IF NOT EXISTS probability_live_adjusted REAL;

ALTER TABLE predictions_current
    ADD COLUMN IF NOT EXISTS live_adjusted_at TIMESTAMPTZ;

-- Fleet summary uses the best available probability per row
DROP MATERIALIZED VIEW IF EXISTS mv_fleet_summary;

CREATE MATERIALIZED VIEW mv_fleet_summary AS
SELECT
    forecast_date,
    hour_of_day,
    context_bucket,
    COUNT(DISTINCT provider_id) AS driver_count,
    AVG(COALESCE(probability_live_adjusted, probability_rain_adjusted, probability_connected))
        AS avg_probability,
    SUM(COALESCE(probability_live_adjusted, probability_rain_adjusted, probability_connected))
        AS expected_connected,
    COUNT(*) FILTER (WHERE activity_state = 'active')   AS active_count,
    COUNT(*) FILTER (WHERE activity_state = 'drifting') AS drifting_count,
    COUNT(*) FILTER (WHERE activity_state = 'inactive') AS inactive_count
FROM predictions_current
GROUP BY forecast_date, hour_of_day, context_bucket
WITH DATA;

CREATE UNIQUE INDEX IF NOT EXISTS idx_mv_fleet_summary
    ON mv_fleet_summary (forecast_date, hour_of_day);
