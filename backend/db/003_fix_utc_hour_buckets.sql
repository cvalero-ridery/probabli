-- Fix legacy change_stream rows bucketed with UTC hour instead of Caracas (UTC-4).
-- Also remove inferred rows written for future hours before the guard existed.

-- Drop duplicate UTC-bucket rows when the correct Caracas hour already exists.
DELETE FROM driver_connections bad
WHERE bad.source = 'change_stream'
  AND bad.hour_of_day >= 4
  AND bad.hour_of_day - EXTRACT(HOUR FROM bad.recorded_at AT TIME ZONE 'America/Caracas')::int = 4
  AND EXISTS (
    SELECT 1
    FROM driver_connections existing
    WHERE existing.provider_id = bad.provider_id
      AND existing.connection_date = bad.connection_date
      AND existing.hour_of_day = bad.hour_of_day - 4
      AND existing.source = 'change_stream'
  );

-- Re-bucket remaining UTC-offset rows to Caracas hour.
UPDATE driver_connections
SET hour_of_day = hour_of_day - 4
WHERE source = 'change_stream'
  AND hour_of_day >= 4
  AND hour_of_day - EXTRACT(HOUR FROM recorded_at AT TIME ZONE 'America/Caracas')::int = 4;

-- Remove inferred rows for hours that have not completed yet today.
DELETE FROM driver_connections
WHERE source = 'inferred'
  AND connection_date = (NOW() AT TIME ZONE 'America/Caracas')::date
  AND hour_of_day > EXTRACT(HOUR FROM NOW() AT TIME ZONE 'America/Caracas')::int;
