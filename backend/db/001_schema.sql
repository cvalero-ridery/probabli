-- ─────────────────────────────────────────────────────────────
--  prob-connect — PostgreSQL Schema v1
--  Applied automatically on first container start via
--  docker-entrypoint-initdb.d/
-- ─────────────────────────────────────────────────────────────

-- Dimension: driver master data
CREATE TABLE IF NOT EXISTS dim_drivers (
    provider_id      INTEGER       PRIMARY KEY,
    mongo_id         VARCHAR(64)   NOT NULL DEFAULT '',
    is_ecr           BOOLEAN       NOT NULL DEFAULT TRUE,
    first_seen_date  DATE          NOT NULL DEFAULT CURRENT_DATE,
    last_seen_date   DATE          NOT NULL DEFAULT CURRENT_DATE,
    is_active        BOOLEAN       NOT NULL DEFAULT TRUE,
    created_at       TIMESTAMPTZ   NOT NULL DEFAULT NOW(),
    updated_at       TIMESTAMPTZ   NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_dim_drivers_mongo ON dim_drivers (mongo_id) WHERE mongo_id != '';

-- Dimension: pre-computed Venezuelan day contexts
CREATE TABLE IF NOT EXISTS dim_calendar (
    date                DATE        PRIMARY KEY,
    weekday_num         SMALLINT    NOT NULL,
    weekday_name        VARCHAR(16) NOT NULL,
    context_bucket      VARCHAR(32) NOT NULL,
    is_holiday          BOOLEAN     NOT NULL DEFAULT FALSE,
    is_banking_holiday  BOOLEAN     NOT NULL DEFAULT FALSE,
    is_post_quincena    BOOLEAN     NOT NULL DEFAULT FALSE
);

-- Fact: pipeline run metadata
CREATE TABLE IF NOT EXISTS fact_pipeline_runs (
    run_id                 VARCHAR(32)  PRIMARY KEY,
    run_timestamp          TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    hist_start             DATE,
    hist_end               DATE,
    recent_start           DATE,
    recent_end             DATE,
    recency_weight         REAL,
    driver_count           INTEGER,
    forecast_window_start  DATE,
    forecast_window_end    DATE,
    duration_seconds       INTEGER,
    cache_hit              BOOLEAN      NOT NULL DEFAULT FALSE
);

CREATE INDEX IF NOT EXISTS idx_pipeline_runs_ts ON fact_pipeline_runs (run_timestamp DESC);

-- Fact: latest prediction per (driver, date, hour) — primary API read table
-- UPSERT on every pipeline run. Always ~(drivers × 5 days × 24h) rows.
CREATE TABLE IF NOT EXISTS predictions_current (
    provider_id           INTEGER      NOT NULL REFERENCES dim_drivers(provider_id),
    forecast_date         DATE         NOT NULL,
    hour_of_day           SMALLINT     NOT NULL CHECK (hour_of_day BETWEEN 0 AND 23),
    run_id                VARCHAR(32)  NOT NULL,
    run_timestamp         TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    probability_base      REAL         NOT NULL DEFAULT 0 CHECK (probability_base BETWEEN 0 AND 1),
    probability_connected REAL         NOT NULL DEFAULT 0 CHECK (probability_connected BETWEEN 0 AND 1),
    activity_state        VARCHAR(16)  NOT NULL DEFAULT 'active',
    activity_confidence   REAL         NOT NULL DEFAULT 1.0,
    days_active_14d       SMALLINT     NOT NULL DEFAULT 0,
    driver_tenure_days    INTEGER      NOT NULL DEFAULT 0,
    context_bucket        VARCHAR(32)  NOT NULL DEFAULT 'normal',
    used_bucket           VARCHAR(32)  NOT NULL DEFAULT 'normal',
    PRIMARY KEY (provider_id, forecast_date, hour_of_day)
);

CREATE INDEX IF NOT EXISTS idx_pc_date_hour
    ON predictions_current (forecast_date, hour_of_day)
    INCLUDE (provider_id, probability_connected, activity_state);

CREATE INDEX IF NOT EXISTS idx_pc_provider_date
    ON predictions_current (provider_id, forecast_date);

CREATE INDEX IF NOT EXISTS idx_pc_probability
    ON predictions_current (forecast_date, hour_of_day, probability_connected DESC);

-- Fact: all historical runs — append-only, for calibration/ML
-- Partitioned by run_date (weekly). Start with a catch-all partition.
CREATE TABLE IF NOT EXISTS predictions_history (
    run_id                VARCHAR(32)  NOT NULL,
    run_date              DATE         NOT NULL,
    provider_id           INTEGER      NOT NULL,
    forecast_date         DATE         NOT NULL,
    hour_of_day           SMALLINT     NOT NULL,
    probability_base      REAL         NOT NULL DEFAULT 0,
    probability_connected REAL         NOT NULL DEFAULT 0,
    activity_state        VARCHAR(16)  NOT NULL DEFAULT 'active',
    activity_confidence   REAL         NOT NULL DEFAULT 1.0,
    days_active_14d       SMALLINT     NOT NULL DEFAULT 0,
    driver_tenure_days    INTEGER      NOT NULL DEFAULT 0,
    context_bucket        VARCHAR(32)  NOT NULL DEFAULT 'normal',
    used_bucket           VARCHAR(32)  NOT NULL DEFAULT 'normal'
) PARTITION BY RANGE (run_date);

-- Initial partition covering all historical data + next 30 days
CREATE TABLE IF NOT EXISTS predictions_history_2026_initial
    PARTITION OF predictions_history
    FOR VALUES FROM ('2026-01-01') TO ('2026-08-01');

CREATE TABLE IF NOT EXISTS predictions_history_2026_w31
    PARTITION OF predictions_history
    FOR VALUES FROM ('2026-08-01') TO ('2026-08-08');

CREATE TABLE IF NOT EXISTS predictions_history_2026_w32
    PARTITION OF predictions_history
    FOR VALUES FROM ('2026-08-08') TO ('2026-08-15');

CREATE INDEX IF NOT EXISTS idx_ph_calibration
    ON predictions_history (provider_id, forecast_date, hour_of_day);

CREATE INDEX IF NOT EXISTS idx_ph_run
    ON predictions_history (run_id);

-- Fact: real-time and batch connection actuals (for calibration)
CREATE TABLE IF NOT EXISTS driver_connections (
    provider_id       INTEGER      NOT NULL REFERENCES dim_drivers(provider_id),
    connection_date   DATE         NOT NULL,
    hour_of_day       SMALLINT     NOT NULL CHECK (hour_of_day BETWEEN 0 AND 23),
    connected         BOOLEAN      NOT NULL,
    source            VARCHAR(32)  NOT NULL DEFAULT 'hourly_batch',
    recorded_at       TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    PRIMARY KEY (connection_date, provider_id, hour_of_day, source)
) PARTITION BY RANGE (connection_date);

CREATE TABLE IF NOT EXISTS driver_connections_2026_initial
    PARTITION OF driver_connections
    FOR VALUES FROM ('2026-01-01') TO ('2026-08-01');

CREATE TABLE IF NOT EXISTS driver_connections_2026_w31
    PARTITION OF driver_connections
    FOR VALUES FROM ('2026-08-01') TO ('2026-08-15');

CREATE INDEX IF NOT EXISTS idx_dc_provider_date
    ON driver_connections (provider_id, connection_date DESC);

CREATE INDEX IF NOT EXISTS idx_dc_date_hour
    ON driver_connections (connection_date, hour_of_day)
    WHERE connected = TRUE;

-- Fact: push notifications log
CREATE TABLE IF NOT EXISTS fact_push_notifications (
    notification_id  BIGSERIAL    PRIMARY KEY,
    sent_at          TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    target_date      DATE         NOT NULL,
    target_hour      SMALLINT     NOT NULL,
    provider_id      INTEGER      NOT NULL REFERENCES dim_drivers(provider_id),
    mongo_id         VARCHAR(64)  NOT NULL DEFAULT '',
    run_id           VARCHAR(32),
    predicted_prob   REAL,
    title            TEXT,
    alert_text       TEXT
);

CREATE INDEX IF NOT EXISTS idx_push_provider ON fact_push_notifications (provider_id, sent_at DESC);
CREATE INDEX IF NOT EXISTS idx_push_target   ON fact_push_notifications (target_date, target_hour);

-- Materialized view: fleet summary per (date, hour) — refreshed after each pipeline run
CREATE MATERIALIZED VIEW IF NOT EXISTS mv_fleet_summary AS
SELECT
    forecast_date,
    hour_of_day,
    context_bucket,
    COUNT(DISTINCT provider_id)                                          AS driver_count,
    AVG(probability_connected)                                           AS avg_probability,
    SUM(probability_connected)                                           AS expected_connected,
    COUNT(*) FILTER (WHERE activity_state = 'active')                    AS active_count,
    COUNT(*) FILTER (WHERE activity_state = 'drifting')                  AS drifting_count,
    COUNT(*) FILTER (WHERE activity_state = 'inactive')                  AS inactive_count
FROM predictions_current
GROUP BY forecast_date, hour_of_day, context_bucket
WITH DATA;

CREATE UNIQUE INDEX IF NOT EXISTS idx_mv_fleet_summary
    ON mv_fleet_summary (forecast_date, hour_of_day);

-- One resolved row per (provider, date, hour) for models and calibration.
-- connected = TRUE when the driver connected at least once in that hour.
CREATE OR REPLACE VIEW v_driver_connections_resolved AS
WITH aggregated AS (
    SELECT
        provider_id,
        connection_date,
        hour_of_day,
        bool_or(connected) AS connected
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
            WHEN 'change_stream' THEN 1
            WHEN 'hourly_snapshot' THEN 2
            WHEN 'reconciliation' THEN 3
            WHEN 'bootstrap_snapshot' THEN 4
            WHEN 'inferred' THEN 5
            ELSE 6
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

-- Calibration view (uses resolved actuals — one row per driver-hour)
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

-- Push impact view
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

-- ─────────────────────────────────────────────────────────────
--  Live Tracking — tablas para Change Stream de MongoDB
--  Agregadas en v2 (2026-06-17)
-- ─────────────────────────────────────────────────────────────

-- Posición y estado actual de cada conductor (1 fila por conductor)
-- UPSERT batch cada 30s desde el tracker. Fuente de datos del mapa.
CREATE TABLE IF NOT EXISTS driver_location_current (
    provider_id           INTEGER          PRIMARY KEY REFERENCES dim_drivers(provider_id),
    mongo_id              VARCHAR(64)      NOT NULL DEFAULT '',
    lat                   DOUBLE PRECISION,
    lng                   DOUBLE PRECISION,
    is_active             SMALLINT,
    is_approved           SMALLINT,
    is_available          SMALLINT,
    location_updated_time TIMESTAMPTZ,
    last_event_at         TIMESTAMPTZ      NOT NULL DEFAULT NOW(),
    updated_at            TIMESTAMPTZ      NOT NULL DEFAULT NOW()
);

-- Índice para el mapa: solo conductores activos y aprobados
CREATE INDEX IF NOT EXISTS idx_dlc_active_approved
    ON driver_location_current (is_active, is_approved)
    WHERE is_active = 1 AND is_approved = 1;

-- Índice espacial básico para bounding-box queries del mapa
CREATE INDEX IF NOT EXISTS idx_dlc_location
    ON driver_location_current (lat, lng)
    WHERE lat IS NOT NULL AND lng IS NOT NULL;

-- Log inmutable de cambios de estado (is_active, is_approved, is_available)
-- Escritura inmediata (no batch) — bajo volumen, alta importancia para el modelo.
-- Particionado semanalmente como driver_connections.
CREATE TABLE IF NOT EXISTS driver_state_changes (
    id             BIGSERIAL    NOT NULL,
    provider_id    INTEGER      NOT NULL REFERENCES dim_drivers(provider_id),
    changed_at     TIMESTAMPTZ  NOT NULL,
    cluster_time   TIMESTAMPTZ,
    field_name     VARCHAR(32)  NOT NULL,   -- 'is_active' | 'is_approved' | 'is_available'
    new_value      SMALLINT,
    operation_type VARCHAR(16),
    resume_token   TEXT,
    PRIMARY KEY (id, changed_at)
) PARTITION BY RANGE (changed_at);

CREATE TABLE IF NOT EXISTS driver_state_changes_2026_initial
    PARTITION OF driver_state_changes
    FOR VALUES FROM ('2026-01-01') TO ('2026-08-01');

CREATE TABLE IF NOT EXISTS driver_state_changes_2026_w31
    PARTITION OF driver_state_changes
    FOR VALUES FROM ('2026-08-01') TO ('2026-08-15');

CREATE TABLE IF NOT EXISTS driver_state_changes_2026_w32
    PARTITION OF driver_state_changes
    FOR VALUES FROM ('2026-08-15') TO ('2026-08-22');

CREATE INDEX IF NOT EXISTS idx_dsc_provider_time
    ON driver_state_changes (provider_id, changed_at DESC);

CREATE INDEX IF NOT EXISTS idx_dsc_field_time
    ON driver_state_changes (field_name, changed_at DESC);

-- Vista para el mapa: conductores activos con posición reciente (< 10 min)
CREATE OR REPLACE VIEW v_live_drivers AS
SELECT
    dlc.provider_id,
    dlc.mongo_id,
    dlc.lat,
    dlc.lng,
    dlc.is_active,
    dlc.is_approved,
    dlc.is_available,
    dlc.location_updated_time,
    dlc.last_event_at,
    EXTRACT(EPOCH FROM (NOW() - dlc.last_event_at)) AS seconds_since_update,
    (NOW() - dlc.last_event_at > INTERVAL '5 minutes') AS is_stale
FROM driver_location_current dlc
WHERE dlc.is_active = 1
  AND dlc.is_approved = 1
  AND dlc.lat IS NOT NULL
  AND dlc.lng IS NOT NULL;
