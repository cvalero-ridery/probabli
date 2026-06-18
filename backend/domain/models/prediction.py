"""
prediction.py — Prediction entity for the ECR driver connectivity model.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Prediction:
    """Probability that a driver will be connected at a given hour on a given date.

    This is the atomic output unit of the pipeline. One Prediction is generated
    for every combination of (driver, forecast_date, hour_of_day).

    Attributes
    ----------
    provider_id : int
        Internal driver identifier.
    forecast_date : str
        ISO date string (YYYY-MM-DD) of the predicted day.
    weekday_num : int
        Day of week in Venezuelan convention (0=Sunday … 6=Saturday).
    hour_of_day : int
        Hour of the day (0–23, local Venezuela time).
    context_bucket : str
        The context bucket the date was classified into:
        'holiday', 'banking_holiday', 'post_quincena', or 'normal'.
    used_bucket : str
        The bucket actually used for the probability lookup.
        May differ from context_bucket if a fallback was applied due to
        insufficient historical data in the primary bucket.
    probability_base : float
        Probability before activity-state and rolling adjustments.
        Preserved for audit and calibration purposes.
    probability_connected : float
        Final adjusted probability after rolling blend, tenure smoothing,
        and activity confidence multiplier.
    is_post_quincena : bool
        Whether the date falls in the post-payment high-demand window.
    is_holiday : bool
        Whether the date is a Venezuelan national holiday.
    is_banking_holiday : bool
        Whether the date is a banking-only holiday.
    """

    provider_id: int
    forecast_date: str        # ISO date string
    weekday_num: int          # 0=Sunday … 6=Saturday (Venezuelan convention)
    hour_of_day: int          # 0-23
    context_bucket: str       # holiday / banking_holiday / post_quincena / normal
    used_bucket: str          # bucket actually used (may differ due to fallback)
    probability_base: float   # before activity adjustment
    probability_connected: float  # final adjusted probability
    is_post_quincena: bool = False
    is_holiday: bool = False
    is_banking_holiday: bool = False
