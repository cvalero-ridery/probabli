-- Migration: resolved connection view for models/calibration (2026-06-17)

CREATE OR REPLACE VIEW v_driver_connections_resolved AS
SELECT DISTINCT ON (provider_id, connection_date, hour_of_day)
    provider_id,
    connection_date,
    hour_of_day,
    connected,
    source,
    recorded_at
FROM driver_connections
ORDER BY
    provider_id,
    connection_date,
    hour_of_day,
    CASE source
        WHEN 'change_stream' THEN 1
        WHEN 'hourly_snapshot' THEN 2
        WHEN 'bootstrap_snapshot' THEN 3
        WHEN 'inferred' THEN 4
        ELSE 5
    END,
    recorded_at DESC;

CREATE OR REPLACE VIEW v_calibration AS
SELECT
    ROUND(p.probability_connected::NUMERIC, 1) AS predicted_bucket,
    AVG(c.connected::INT)                       AS actual_rate,
    COUNT(*)                                    AS sample_size
FROM predictions_history p
JOIN v_driver_connections_resolved c
    ON  p.provider_id   = c.provider_id
    AND p.forecast_date = c.connection_date
    AND p.hour_of_day   = c.hour_of_day
GROUP BY 1
ORDER BY 1;

CREATE OR REPLACE VIEW v_push_impact AS
SELECT
    push.target_date,
    push.target_hour,
    COUNT(DISTINCT push.provider_id)    AS drivers_notified,
    AVG(push.predicted_prob)            AS avg_predicted_prob,
    AVG(c.connected::INT)               AS avg_actual_rate
FROM fact_push_notifications push
LEFT JOIN v_driver_connections_resolved c
    ON  c.provider_id     = push.provider_id
    AND c.connection_date  = push.target_date
    AND c.hour_of_day      = push.target_hour
GROUP BY push.target_date, push.target_hour;
