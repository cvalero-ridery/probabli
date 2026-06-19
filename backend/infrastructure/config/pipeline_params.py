"""
pipeline_params.py — Tuning parameters for the ECR prediction pipeline.

All parameters have sensible defaults extracted from the original ecr_config.py.
Override individual values by instantiating PipelineParams with keyword arguments,
or use the DEFAULT_PARAMS singleton for the standard configuration.

These are configuration constants — not domain logic. They belong in infrastructure
because they could theoretically be loaded from a database or config file in the
future.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class PipelineParams:
    """Tuning parameters for the prediction pipeline. All values have sensible defaults.

    Date windows
    ------------
    forecast_days : int
        Number of days to forecast (always includes today as day 1).
    recency_window_days : int
        How many recent days are used for the recency correction phase.
    recency_weight : int
        Each recent observation counts as this many historical observations.
        Higher = more weight on the last N days vs the full-year baseline.

    Probability computation
    -----------------------
    min_bucket_days : int
        Minimum historical days required in a context bucket to trust its
        probability estimate. Below this, fall back to the next general bucket.

    Activity state classification
    -----------------------------
    activity_window_days : int
        Lookback window (days) to assess if a driver is still active.
    activity_threshold_active : int
        Minimum active days (of the last activity_window_days) to classify
        a driver as 'active'. Between 1 and threshold-1 = 'drifting'. 0 = 'inactive'.
    confidence_active : float
        Probability multiplier for active drivers (no change = 1.00).
    confidence_drifting : float
        Probability multiplier for drifting drivers (partial discount = 0.55).
    confidence_inactive : float
        Probability multiplier for inactive drivers (heavy discount = 0.15).

    Rolling rate blend
    ------------------
    rolling_window_days : int
        Lookback window for computing the recent hourly connection rate.
    rolling_blend_weight : float
        Weight given to the rolling rate vs the historical estimate.
        0.25 = 25% rolling (14-day) + 75% historical (year-long).

    Tenure smoothing
    ----------------
    tenure_min_days : int
        Days of history needed before a driver's individual profile gets full
        weight. New drivers (< tenure_min_days) are blended toward the fleet
        average to reduce noise from sparse data.

    Schedule classification
    -----------------------
    schedule_indet_threshold : float
        Minimum overall average probability for a driver to be assigned a shift
        block. Below this threshold → 'Undetermined' (practically inactive).

    Weekday and shift definitions
    -----------------------------
    weekday_names : tuple[str, ...]
        Day names indexed by Venezuelan weekday convention (0=Sunday … 6=Saturday).
    schedule_blocks : tuple[tuple[str, tuple[int, ...]], ...]
        Ordered sequence of (block_name, hour_tuple) pairs defining the 5 shift
        blocks used for driver schedule classification.
    """

    # Date windows
    forecast_days: int = 5
    recency_window_days: int = 3
    recency_weight: int = 5

    # Probability computation
    min_bucket_days: int = 3

    # Activity state classification
    activity_window_days: int = 14
    activity_threshold_active: int = 4
    confidence_active: float = 1.00
    confidence_drifting: float = 0.55
    confidence_inactive: float = 0.15

    # Rolling rate blend
    rolling_window_days: int = 14
    rolling_blend_weight: float = 0.25

    # Tenure smoothing
    tenure_min_days: int = 21

    # Schedule classification
    schedule_indet_threshold: float = 0.02

    # Rain sensitivity (Caracas only)
    # rain_mm_threshold: any hour with citywide avg rain > this is "rainy"
    # min_rain_samples: minimum rainy (and dry) slots required to compute sensitivity
    # rain_effect_min_mm: below this forecast mm/h, rain adjustment has zero weight
    # rain_effect_full_mm: at or above this mm/h, rain adjustment reaches full weight
    rain_mm_threshold: float = 0.2
    min_rain_samples: int = 20
    rain_effect_min_mm: float = 0.2
    rain_effect_full_mm: float = 2.5

    # Live connection adjustment (today only, every 15 min)
    live_peak_hour_threshold: float = 0.20
    live_connected_now_blend: float = 0.82
    live_momentum_weight: float = 0.35
    live_fatigue_penalty_max: float = 0.75
    live_partial_shift_decay: float = 0.60
    live_late_start_penalty: float = 0.45

    # Venezuelan weekday names (0=Sunday … 6=Saturday)
    weekday_names: tuple[str, ...] = (
        "Sunday", "Monday", "Tuesday", "Wednesday",
        "Thursday", "Friday", "Saturday",
    )

    # Schedule shift blocks: (block_name, hours)
    schedule_blocks: tuple[tuple[str, tuple[int, ...]], ...] = (
        ("Dawn",      tuple(range(0, 6))),     # 00:00-05:59
        ("Morning",   tuple(range(6, 11))),    # 06:00-10:59
        ("Midday",    tuple(range(11, 15))),   # 11:00-14:59
        ("Afternoon", tuple(range(15, 20))),   # 15:00-19:59 (main peak)
        ("Night",     tuple(range(20, 24))),   # 20:00-23:59
    )


DEFAULT_PARAMS = PipelineParams()
"""Pre-built instance with all default values. Use this unless overrides are needed."""
