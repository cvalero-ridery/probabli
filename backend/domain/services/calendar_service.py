"""
calendar_service.py — Thin wrapper around date classification logic.

Provides a convenient entry point for the Venezuelan payment calendar and
holiday logic. All actual logic lives in domain/models/day_context.py.

Venezuelan payment calendar
----------------------------
Ridery pays drivers on the 1st and 15th of each month ('quincena' = fortnight).
The 5 days immediately following each payment date are classified as
'post_quincena' — a high-demand period when drivers are more motivated to work.

This creates two windows per month:
  - Days 2–6   (after the 1st pay date)
  - Days 16–20 (after the 15th pay date)

These windows are used as a separate context bucket in the prediction model,
because driver behavior differs significantly in the days right after receiving
their earnings (higher connection probability, different peak hours).

Holiday classification
----------------------
Venezuela has two layers of holidays:
1. National holidays (_NATIONAL_HOLIDAYS): official public holidays declared
   in the Official Gazette. All economic activity is reduced.
2. Banking-only holidays (_BANKING_ONLY_HOLIDAYS): days when banks close per
   SUDEBAN directive, but that are not official national holidays. These affect
   the formal economy less severely. Examples: Holy Monday/Tuesday/Wednesday,
   All Saints' Day.

Bucket priority order
---------------------
When classifying a date, the bucket is assigned with this priority:
  holiday > banking_holiday > post_quincena > normal

If the primary bucket has insufficient historical data (< MIN_BUCKET_DAYS days),
the model falls back to the next more general bucket.
"""

from __future__ import annotations

import datetime as dt

from domain.models.day_context import (
    DayContext,
    classify_date,
    is_post_quincena,
    is_national_holiday,
    is_banking_holiday,
)

__all__ = [
    "DayContext",
    "classify_date",
    "is_post_quincena",
    "is_national_holiday",
    "is_banking_holiday",
    "get_forecast_dates",
]


def get_forecast_dates(today: dt.date, n_days: int) -> list[dt.date]:
    """Return the list of forecast dates starting from today.

    Parameters
    ----------
    today : dt.date
        The pipeline reference date (inclusive first day).
    n_days : int
        Total number of forecast days.

    Returns
    -------
    list[dt.date]
        Dates [today, today+1, ..., today+(n_days-1)].
    """
    return [today + dt.timedelta(days=i) for i in range(n_days)]
