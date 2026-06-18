"""
sqlite_adapter.py — Concrete implementation of PredictionStore using SQLite.

Maintains a history database of pipeline runs and their predictions. This
enables future model calibration by joining predictions with actual connection
data, and tracks push notifications sent via the Braze proxy.

Schema overview
---------------
prediction_runs     — one row per pipeline execution (metadata + date windows)
predictions         — one row per (run, driver, date, hour) prediction
push_notifications  — push notifications sent via the API/proxy (for attribution)
"""

from __future__ import annotations

import datetime as _dt
import sqlite3
from pathlib import Path

from domain.ports.prediction_store import PredictionStore


class SQLiteAdapter(PredictionStore):
    """Implements PredictionStore using a local SQLite file.

    SQLite is used for the history database because it requires no separate
    server process and is sufficient for the write-once-per-day access pattern
    of this pipeline.

    Parameters
    ----------
    db_path : Path
        Absolute path to the SQLite database file. The parent directory
        must exist (created by the application startup or pipeline runner).
    """

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path

    def init_schema(self) -> None:
        """Create all tables and indexes if they do not exist. Idempotent.

        Tables
        ------
        prediction_runs
            Metadata for each pipeline execution: date windows, parameters,
            driver count. One row per run.
        predictions
            Per-driver hourly probability predictions. Linked to prediction_runs
            via run_id. Indexed for efficient future ML calibration queries:
            ``SELECT p.probability_connected, a.connected
               FROM predictions p
               JOIN actuals a USING (provider_id, forecast_date, hour_of_day)
               WHERE p.run_id = (run closest to forecast_date)``
        push_notifications
            Push notifications sent via the proxy/API. Linked to predictions
            by (provider_id, target_date, target_hour) for attribution analysis.
        """
        with sqlite3.connect(self._db_path) as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS prediction_runs (
                    run_id                TEXT PRIMARY KEY,
                    run_date              TEXT NOT NULL,
                    hist_start            TEXT,
                    hist_end              TEXT,
                    recent_start          TEXT,
                    recent_end            TEXT,
                    recency_weight        REAL,
                    driver_count          INTEGER,
                    forecast_window_start TEXT,
                    forecast_window_end   TEXT
                );

                CREATE TABLE IF NOT EXISTS predictions (
                    run_id                TEXT    NOT NULL,
                    provider_id           INTEGER NOT NULL,
                    forecast_date         TEXT    NOT NULL,
                    weekday_num           INTEGER,
                    hour_of_day           INTEGER NOT NULL,
                    is_post_quincena      INTEGER,   -- 0/1
                    is_holiday            INTEGER,   -- 0/1
                    is_banking_holiday    INTEGER,   -- 0/1
                    context_bucket        TEXT,
                    used_bucket           TEXT,
                    probability_connected REAL,
                    FOREIGN KEY (run_id) REFERENCES prediction_runs(run_id)
                );

                -- Indexes for future ML calibration queries
                CREATE INDEX IF NOT EXISTS idx_pred_run
                    ON predictions (run_id);
                CREATE INDEX IF NOT EXISTS idx_pred_date
                    ON predictions (forecast_date);
                CREATE INDEX IF NOT EXISTS idx_pred_provider_date
                    ON predictions (provider_id, forecast_date);

                -- Push notification history for attribution analysis
                -- Cross-reference with predictions to measure whether push
                -- notifications increased the probability of connection
                -- in the targeted hour.
                CREATE TABLE IF NOT EXISTS push_notifications (
                    id               INTEGER PRIMARY KEY AUTOINCREMENT,
                    sent_at          TEXT    NOT NULL,   -- ISO timestamp of send
                    target_date      TEXT    NOT NULL,   -- filter target date
                    target_hour      INTEGER NOT NULL,   -- filter target hour (0-23)
                    provider_id      INTEGER NOT NULL,
                    mongo_id         TEXT    NOT NULL,
                    title            TEXT,
                    alert_text       TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_push_provider
                    ON push_notifications (provider_id);
                CREATE INDEX IF NOT EXISTS idx_push_target
                    ON push_notifications (target_date, target_hour);
            """)

    def save_run(self, run_meta: dict, raw_rows: list[dict]) -> str:
        """Persist a pipeline run and all its predictions atomically.

        Uses a single SQLite transaction: if any insert fails, the entire run
        is rolled back, preventing partial/corrupt data in the history.

        Parameters
        ----------
        run_meta : dict
            Pipeline run metadata with keys: run_date, hist_start, hist_end,
            recent_start, recent_end, recency_weight, driver_count,
            forecast_window_start, forecast_window_end.
        raw_rows : list[dict]
            Adjusted prediction rows. Each must have: provider_id, forecast_date,
            weekday_num, hour_of_day, is_post_quincena, is_holiday,
            is_banking_holiday, context_bucket, used_bucket, probability_connected.

        Returns
        -------
        str
            ISO timestamp used as the run_id (e.g. '2026-06-16T14:30:00').
        """
        run_id = _dt.datetime.now().isoformat(timespec="seconds")
        try:
            with sqlite3.connect(self._db_path) as conn:
                conn.execute(
                    "INSERT INTO prediction_runs VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (
                        run_id,
                        run_meta["run_date"],
                        run_meta["hist_start"],
                        run_meta["hist_end"],
                        run_meta["recent_start"],
                        run_meta["recent_end"],
                        run_meta["recency_weight"],
                        run_meta["driver_count"],
                        run_meta["forecast_window_start"],
                        run_meta["forecast_window_end"],
                    ),
                )
                conn.executemany(
                    "INSERT INTO predictions VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    [
                        (
                            run_id,
                            int(row["provider_id"]),
                            row["forecast_date"],
                            int(row["weekday_num"]),
                            int(row["hour_of_day"]),
                            1 if row.get("is_post_quincena")  == "true" else 0,
                            1 if row.get("is_holiday")         == "true" else 0,
                            1 if row.get("is_banking_holiday") == "true" else 0,
                            row.get("context_bucket", ""),
                            row.get("used_bucket", ""),
                            float(row["probability_connected"]),
                        )
                        for row in raw_rows
                    ],
                )
            print(
                f"  [SQLite] Run saved: {self._db_path.name}"
                f"  (run_id={run_id}, {len(raw_rows):,} rows)"
            )
        except Exception as exc:
            print(f"  [SQLite] Warning: could not save run history: {exc}")
        return run_id

    def import_push_log(self, records: list[dict]) -> int:
        """Persist push notification records from the browser-exported JSON.

        The browser export format is:
        [{sent_at, target_date, target_hour, provider_ids: [...], mongo_ids: [...], title, alert}, ...]

        Idempotent: records with the same (sent_at, provider_id) pair are
        silently skipped via INSERT OR IGNORE.

        Parameters
        ----------
        records : list[dict]
            Parsed push log records from the browser JSON export.

        Returns
        -------
        int
            Number of new rows inserted (excludes skipped duplicates).
        """
        inserted = 0
        with sqlite3.connect(self._db_path) as conn:
            conn.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS idx_push_unique
                ON push_notifications (sent_at, provider_id)
            """)
            for entry in records:
                sent_at     = entry.get("sent_at", "")
                target_date = entry.get("target_date", "")
                target_hour = int(entry.get("target_hour") or 0)
                title       = entry.get("title", "")
                alert_text  = entry.get("alert", "")
                pids        = entry.get("provider_ids", [])
                mids        = entry.get("mongo_ids", [])
                for pid, mid in zip(pids, mids):
                    try:
                        conn.execute(
                            """INSERT OR IGNORE INTO push_notifications
                               (sent_at, target_date, target_hour, provider_id, mongo_id, title, alert_text)
                               VALUES (?,?,?,?,?,?,?)""",
                            (sent_at, target_date, target_hour, int(pid), mid, title, alert_text),
                        )
                        inserted += conn.execute("SELECT changes()").fetchone()[0]
                    except Exception as exc:
                        print(f"  [SQLite] Warning: skipped row ({pid}): {exc}")
        return inserted
