"""Derive per-driver shift blocks from raw prediction CSV rows."""

from __future__ import annotations

from domain.services.prediction_engine import compute_driver_schedules
from infrastructure.config.pipeline_params import DEFAULT_PARAMS


def compute_shift_blocks(raw_rows: list[dict]) -> dict[str, str]:
    """Classify each driver into a dominant shift block.

    Uses the same logic as the pipeline export step: averages hourly
    probabilities across all forecast days in the CSV window.
    """
    params = DEFAULT_PARAMS
    return compute_driver_schedules(
        raw_rows,
        params.schedule_blocks,
        params.schedule_indet_threshold,
    )
