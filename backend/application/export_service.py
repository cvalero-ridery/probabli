"""
export_service.py — Writes pipeline outputs to CSV and JavaScript data files.

Responsible for Phase 4 of the ECR prediction pipeline: serializing the
computed prediction rows into consumable output formats:
  - Raw CSV: one row per (driver, date, hour) with all fields
  - Summary CSV: fleet averages per (date, hour)
  - JS data blob: complete JSON payload embedded in a JS assignment statement
                  for use by the HTML dashboard
"""

from __future__ import annotations

import csv
import datetime as dt
import json
from pathlib import Path

from domain.services.prediction_engine import compute_driver_schedules

# Column definitions for raw and summary CSVs
_RAW_FIELDNAMES = [
    "provider_id", "mongo_id", "city", "forecast_date", "weekday_num", "weekday_name",
    "hour_of_day", "is_post_quincena", "is_holiday", "is_banking_holiday",
    "context_bucket", "used_bucket",
    "probability_connected", "probability_base",
    "rolling_rate_14d", "probability_after_rolling",
    "group_prior_probability", "tenure_weight", "probability_after_tenure",
    "activity_multiplier", "days_since_last_connection",
    "activity_state", "activity_confidence", "days_active_14d", "driver_tenure_days",
]

_SUMMARY_FIELDNAMES = [
    "forecast_date", "weekday_num", "weekday_name", "hour_of_day",
    "is_post_quincena", "is_holiday", "is_banking_holiday", "context_bucket",
    "avg_probability_connected", "ecr_driver_count", "expected_connected_drivers",
]


class ExportService:
    """Handles all file output for the ECR prediction pipeline.

    Parameters
    ----------
    data_dir : Path
        Root data directory. Raw CSVs are written to ``data_dir/raw/``.
        The JS blob is written to ``data_dir/`` directly.

    Examples
    --------
    >>> exporter = ExportService(Path("/app/data"))
    >>> raw_path = exporter.write_raw_csv(raw_rows, dt.date.today())
    >>> summary_path = exporter.write_summary_csv(summary_rows, dt.date.today())
    >>> js_path = exporter.write_js_blob(raw_rows, summary_rows, meta, today)
    """

    def __init__(self, data_dir: Path) -> None:
        self._data_dir = data_dir
        self._raw_dir = data_dir / "raw"
        self._raw_dir.mkdir(parents=True, exist_ok=True)

    def _slug(self, today: dt.date, n_days: int) -> str:
        """Generate the date-range slug used in output filenames."""
        forecast_end = today + dt.timedelta(days=n_days - 1)
        return f"{today.isoformat()}_to_{forecast_end.isoformat()}"

    def write_raw_csv(self, rows: list[dict], today: dt.date, n_days: int = 5) -> Path:
        """Write the raw per-(driver, date, hour) prediction rows to CSV.

        Parameters
        ----------
        rows : list[dict]
            Adjusted prediction rows from apply_adjustments().
        today : dt.date
            Pipeline reference date (used in the filename).
        n_days : int
            Forecast window length (used in the filename).

        Returns
        -------
        Path
            Absolute path of the written CSV file.
        """
        slug = self._slug(today, n_days)
        path = self._raw_dir / f"ecr_driver_forecast_raw_{slug}.csv"
        self._write_csv(path, _RAW_FIELDNAMES, rows)
        return path

    def write_summary_csv(self, rows: list[dict], today: dt.date, n_days: int = 5) -> Path:
        """Write the fleet-level summary (average per date/hour) to CSV.

        Parameters
        ----------
        rows : list[dict]
            Summary rows from recompute_summary().
        today : dt.date
            Pipeline reference date (used in the filename).
        n_days : int
            Forecast window length (used in the filename).

        Returns
        -------
        Path
            Absolute path of the written CSV file.
        """
        slug = self._slug(today, n_days)
        path = self._raw_dir / f"ecr_driver_forecast_summary_{slug}.csv"
        self._write_csv(path, _SUMMARY_FIELDNAMES, rows)
        return path

    def write_js_blob(
        self,
        raw_rows: list[dict],
        summary_rows: list[dict],
        meta: dict,
        today: dt.date,
        schedule_blocks: tuple[tuple[str, tuple[int, ...]], ...],
        schedule_indet_threshold: float,
        activity_states: dict[int, dict] | None = None,
        driver_tenure: dict[int, int] | None = None,
        days_since: dict[int, int] | None = None,
        driver_mongo_ids: dict[int, str] | None = None,
        confidence_inactive: float = 0.15,
        driver_cities: dict[int, str] | None = None,
        rain_sensitivities: dict[int, dict] | None = None,
    ) -> Path:
        """Write the complete JSON payload as a JavaScript variable assignment.

        The output is a ``.js`` file containing:
        ``window.ECR_DRIVER_WEEKLY_PROFILE = {...};``

        This can be loaded via ``<script src="...">`` in the HTML dashboard
        to hydrate the visualization without a backend API call.

        Parameters
        ----------
        raw_rows : list[dict]
            Adjusted prediction rows.
        summary_rows : list[dict]
            Fleet-level summary rows.
        meta : dict
            Run metadata (date windows, parameters, counts).
        today : dt.date
            Pipeline reference date.
        schedule_blocks : tuple
            Shift block definitions for driver schedule classification.
        schedule_indet_threshold : float
            Threshold below which a driver is classified as 'Undetermined'.
        activity_states : dict[int, dict] | None
            Output of compute_activity_states(). Optional.
        driver_tenure : dict[int, int] | None
            Output of compute_driver_tenure(). Optional.
        days_since : dict[int, int] | None
            Output of compute_days_since_last_connection(). Optional.
        driver_mongo_ids : dict[int, str] | None
            Mapping of provider_id → mongo_id. Optional.
        confidence_inactive : float
            Default confidence for drivers not in activity_states.

        Returns
        -------
        Path
            Absolute path of the written JS file.
        """
        provider_ids   = sorted({int(r["provider_id"]) for r in raw_rows})
        forecast_dates = sorted({r["forecast_date"] for r in raw_rows})
        driver_schedules = compute_driver_schedules(raw_rows, schedule_blocks, schedule_indet_threshold)

        # Build per-driver activity summary
        driver_activity: dict[str, dict] = {}
        for pid in provider_ids:
            act = (activity_states or {}).get(
                pid,
                {"state": "inactive", "confidence": confidence_inactive, "days_active_14d": 0},
            )
            rain = (rain_sensitivities or {}).get(pid, {})
            driver_activity[str(pid)] = {
                "state":                      act["state"],
                "confidence":                 act["confidence"],
                "days_active_14d":            act["days_active_14d"],
                "tenure_days":                (driver_tenure or {}).get(pid, 0),
                "days_since_last_connection": (days_since or {}).get(pid, 999),
                "city":                       (driver_cities or {}).get(pid, ""),
                "rain_sensitivity":           rain.get("sensitivity"),
                "rain_sensitivity_samples":   rain.get("samples", 0),
                "rain_rate_rainy":            rain.get("rate_rainy"),
                "rain_rate_dry":              rain.get("rate_dry"),
            }

        # {str(provider_id): mongo_id} — for push notification targeting in JS
        driver_mongo_ids_str: dict[str, str] = {
            str(pid): (driver_mongo_ids or {}).get(pid, "")
            for pid in provider_ids
        }

        payload = {
            "meta": {
                **meta,
                "forecast_window_start": forecast_dates[0] if forecast_dates else None,
                "forecast_window_end":   forecast_dates[-1] if forecast_dates else None,
                "generated_on":          today.isoformat(),
                "driver_count":          len(provider_ids),
                "raw_row_count":         len(raw_rows),
                "summary_row_count":     len(summary_rows),
            },
            "summary":          summary_rows,
            "raw":              raw_rows,
            "provider_ids":     provider_ids,
            "driver_schedules": driver_schedules,
            "driver_activity":  driver_activity,
            "driver_mongo_ids": driver_mongo_ids_str,
        }

        js_content = (
            "window.ECR_DRIVER_WEEKLY_PROFILE = "
            + json.dumps(payload, ensure_ascii=True)
            + ";\n"
        )

        js_path = self._data_dir / "ecr_driver_weekly_profile_data.js"
        js_path.write_text(js_content, encoding="utf-8")
        return js_path

    @staticmethod
    def _write_csv(path: Path, fieldnames: list[str], rows: list[dict]) -> None:
        """Write rows to a CSV file with the given column order.

        Extra fields in rows are silently ignored (extrasaction='ignore').
        """
        with path.open("w", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=fieldnames, extrasaction="ignore")
            writer.writeheader()
            for row in rows:
                writer.writerow(row)
