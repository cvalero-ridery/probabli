-- Migration: Redshift-sourced connection actuals (authoritative for historical hours)

CREATE OR REPLACE VIEW v_driver_connections_resolved AS
WITH aggregated AS (
    SELECT
        provider_id,
        connection_date,
        hour_of_day,
        COALESCE(
            bool_or(connected) FILTER (WHERE source = 'redshift'),
            bool_or(connected)
        ) AS connected
    FROM driver_connections
    GROUP BY provider_id, connection_date, hour_of_day
),
best_source AS (
    SELECT DISTINCT ON (provider_id, connection_date, hour_of_day)
        provider_id,
        connection_date,
        hour_of_day,
        source,
        recorded_at
    FROM driver_connections
    ORDER BY
        provider_id,
        connection_date,
        hour_of_day,
        CASE source
            WHEN 'redshift' THEN 1
            WHEN 'change_stream' THEN 2
            WHEN 'hourly_snapshot' THEN 3
            WHEN 'reconciliation' THEN 4
            WHEN 'bootstrap_snapshot' THEN 5
            WHEN 'inferred' THEN 6
            ELSE 7
        END,
        recorded_at DESC
)
SELECT
    a.provider_id,
    a.connection_date,
    a.hour_of_day,
    a.connected,
    s.source,
    s.recorded_at
FROM aggregated a
JOIN best_source s
    ON  s.provider_id = a.provider_id
    AND s.connection_date = a.connection_date
    AND s.hour_of_day = a.hour_of_day;
