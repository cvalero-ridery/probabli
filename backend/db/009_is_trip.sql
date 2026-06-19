-- Add is_trip (MongoDB providers.is_trip array) to live driver state.

ALTER TABLE driver_location_current
    ADD COLUMN IF NOT EXISTS is_trip JSONB NOT NULL DEFAULT '[]'::jsonb;

-- CREATE OR REPLACE cannot insert a column in the middle of the column list,
-- so the view is dropped and recreated to add is_trip.
DROP VIEW IF EXISTS v_live_drivers;
CREATE VIEW v_live_drivers AS
SELECT
    dlc.provider_id,
    dlc.mongo_id,
    dlc.lat,
    dlc.lng,
    dlc.is_active,
    dlc.is_approved,
    dlc.is_available,
    dlc.is_trip,
    dlc.location_updated_time,
    dlc.last_event_at,
    EXTRACT(EPOCH FROM (NOW() - dlc.last_event_at)) AS seconds_since_update,
    (NOW() - dlc.last_event_at > INTERVAL '5 minutes') AS is_stale
FROM driver_location_current dlc
WHERE dlc.is_active = 1
  AND dlc.is_approved = 1
  AND dlc.lat IS NOT NULL
  AND dlc.lng IS NOT NULL;
