"""
prediction_store.py — Port (abstract interface) for persisting prediction runs.

Implementations live in infrastructure/database/. This module defines
ONLY the contract — no I/O, no imports from infrastructure.
"""

from abc import ABC, abstractmethod


class PredictionStore(ABC):
    """Port: persists prediction runs and their results.

    Stores prediction metadata (run parameters, date windows) and the
    full set of per-driver hourly predictions for each pipeline run.
    This enables future calibration by joining predictions with actuals.
    """

    @abstractmethod
    def init_schema(self) -> None:
        """Create tables and indexes if they do not exist. Idempotent.

        Safe to call on every pipeline startup. Will not modify existing data.
        """
        ...

    @abstractmethod
    def save_run(self, run_meta: dict, raw_rows: list[dict]) -> str:
        """Persist a prediction run atomically. Returns the run_id.

        Parameters
        ----------
        run_meta : dict
            Pipeline run metadata:
            - run_date, hist_start, hist_end, recent_start, recent_end
            - recency_weight, driver_count
            - forecast_window_start, forecast_window_end
        raw_rows : list[dict]
            Adjusted prediction rows from the pipeline output.
            Each row must have: provider_id, forecast_date, weekday_num,
            hour_of_day, is_post_quincena, is_holiday, is_banking_holiday,
            context_bucket, used_bucket, probability_connected.

        Returns
        -------
        str
            ISO timestamp used as run_id (e.g. '2026-06-16T14:30:00').
        """
        ...

    @abstractmethod
    def import_push_log(self, records: list[dict]) -> int:
        """Persist push notification records. Returns count of rows inserted.

        Idempotent: records already present (same sent_at + provider_id)
        are silently skipped. No duplicates will be created.

        Parameters
        ----------
        records : list[dict]
            Each dict from the browser-exported push log JSON:
            - sent_at, target_date, target_hour
            - provider_ids (list), mongo_ids (list)
            - title, alert
        """
        ...
