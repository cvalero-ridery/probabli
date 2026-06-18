"""
csv_reader.py — Utility for reading prediction CSVs from the data/raw/ directory.

The API serves data from pre-computed CSVs rather than querying the SQLite database
on every request. This keeps the API fast and stateless.

Filename pattern:
    ecr_driver_forecast_raw_YYYY-MM-DD_to_YYYY-MM-DD.csv
    ecr_driver_forecast_summary_YYYY-MM-DD_to_YYYY-MM-DD.csv
"""

from __future__ import annotations

import csv
import datetime as dt
from pathlib import Path

from fastapi import HTTPException


def _find_csv_for_date(raw_dir: Path, prefix: str, target_date: str) -> Path:
    """Find the CSV file whose forecast window contains the target_date.

    Parameters
    ----------
    raw_dir : Path
        Directory containing the CSV files (data/raw/).
    prefix : str
        File prefix to match (e.g. 'ecr_driver_forecast_raw').
    target_date : str
        ISO date string (YYYY-MM-DD) to look up.

    Returns
    -------
    Path
        Path to the matching CSV file.

    Raises
    ------
    HTTPException (404)
        If no CSV file covers the requested date, or no CSV files exist.
    """
    try:
        date_obj = dt.date.fromisoformat(target_date)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Invalid date format: {target_date}")

    candidates = sorted(raw_dir.glob(f"{prefix}_*.csv"), reverse=True)
    if not candidates:
        raise HTTPException(status_code=404, detail="No prediction CSV files found. Run the pipeline first.")

    for path in candidates:
        # Extract dates from filename: prefix_START_to_END.csv
        stem = path.stem  # e.g. ecr_driver_forecast_raw_2026-06-16_to_2026-06-20
        parts = stem.split("_")
        try:
            # Find the two ISO date strings in the filename
            dates = [p for p in parts if len(p) == 10 and p[4] == "-" and p[7] == "-"]
            if len(dates) >= 2:
                start = dt.date.fromisoformat(dates[0])
                end   = dt.date.fromisoformat(dates[1])
                if start <= date_obj <= end:
                    return path
        except (ValueError, IndexError):
            continue

    raise HTTPException(
        status_code=404,
        detail=f"No prediction CSV covers date {target_date}. Run the pipeline for this date.",
    )


def read_raw_csv(raw_dir: Path, target_date: str) -> list[dict]:
    """Read all rows from the raw CSV file covering the target_date.

    Parameters
    ----------
    raw_dir : Path
        Directory containing the raw CSV files.
    target_date : str
        ISO date string to look up.

    Returns
    -------
    list[dict]
        All rows from the CSV as dicts (all values are strings).
    """
    path = _find_csv_for_date(raw_dir, "ecr_driver_forecast_raw", target_date)
    with path.open(newline="") as fh:
        return list(csv.DictReader(fh))


def read_summary_csv(raw_dir: Path, target_date: str) -> list[dict]:
    """Read all rows from the summary CSV file covering the target_date.

    Parameters
    ----------
    raw_dir : Path
        Directory containing the summary CSV files.
    target_date : str
        ISO date string to look up.

    Returns
    -------
    list[dict]
        All rows from the CSV as dicts (all values are strings).
    """
    path = _find_csv_for_date(raw_dir, "ecr_driver_forecast_summary", target_date)
    with path.open(newline="") as fh:
        return list(csv.DictReader(fh))


def get_latest_run_date(raw_dir: Path) -> str | None:
    """Return the most recent pipeline run date based on CSV filenames.

    Parameters
    ----------
    raw_dir : Path
        Directory containing the raw CSV files.

    Returns
    -------
    str | None
        ISO date string of the most recent run, or None if no CSVs found.
    """
    candidates = sorted(raw_dir.glob("ecr_driver_forecast_raw_*.csv"), reverse=True)
    if not candidates:
        return None
    stem = candidates[0].stem
    parts = stem.split("_")
    dates = [p for p in parts if len(p) == 10 and p[4] == "-" and p[7] == "-"]
    return dates[0] if dates else None
