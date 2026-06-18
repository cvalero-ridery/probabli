"""
day_context.py — Date classification for the ECR prediction pipeline.

Classifies any date into its context bucket based on:
- Venezuelan payment calendar (post-quincena windows)
- National holidays (source: Official Gazette)
- Banking-only holidays (source: SUDEBAN)

The bucket system determines which historical data slice is used when
computing connection probabilities. Priority: holiday > banking_holiday >
post_quincena > normal.

All logic is pure — no I/O, no side effects.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

# ─────────────────────────────────────────────────────────────
#  Payment calendar constants
# ─────────────────────────────────────────────────────────────

_PAY_DAYS_OF_MONTH: list[int] = [1, 15]
"""Days of the month on which Ridery pays drivers."""

_POST_QUINCENA_WINDOW: int = 5
"""Number of days after each pay date considered 'high-demand'.
  After the 1st:  days 2–6 of the month
  After the 15th: days 16–20 of the month
"""

# ─────────────────────────────────────────────────────────────
#  Holiday calendars (Venezuela, 2025-2027)
# ─────────────────────────────────────────────────────────────
#
#  Source: Official Gazette + SUDEBAN (banking holidays)
#  Update annually. Variable holidays (Carnival, Holy Week) are
#  fixed for 2025-2027; add future years when published.

_NATIONAL_HOLIDAYS: frozenset[dt.date] = frozenset({
    # ── 2025 ──────────────────────────────────────────────────
    dt.date(2025, 1, 1),    # New Year's Day
    dt.date(2025, 3, 3),    # Carnival Monday
    dt.date(2025, 3, 4),    # Carnival Tuesday
    dt.date(2025, 4, 17),   # Holy Thursday
    dt.date(2025, 4, 18),   # Good Friday
    dt.date(2025, 4, 19),   # Declaration of Independence (1810)
    dt.date(2025, 5, 1),    # Labour Day
    dt.date(2025, 6, 24),   # Battle of Carabobo
    dt.date(2025, 7, 5),    # Independence Day
    dt.date(2025, 7, 24),   # Simon Bolivar's Birthday
    dt.date(2025, 10, 12),  # Day of Indigenous Resistance
    dt.date(2025, 12, 24),  # Christmas Eve
    dt.date(2025, 12, 25),  # Christmas Day
    dt.date(2025, 12, 31),  # New Year's Eve
    # ── 2026 ──────────────────────────────────────────────────
    dt.date(2026, 1, 1),    # New Year's Day
    dt.date(2026, 2, 16),   # Carnival Monday
    dt.date(2026, 2, 17),   # Carnival Tuesday
    dt.date(2026, 4, 2),    # Holy Thursday
    dt.date(2026, 4, 3),    # Good Friday
    dt.date(2026, 4, 19),   # Declaration of Independence
    dt.date(2026, 5, 1),    # Labour Day
    dt.date(2026, 6, 24),   # Battle of Carabobo
    dt.date(2026, 7, 5),    # Independence Day
    dt.date(2026, 7, 24),   # Simon Bolivar's Birthday
    dt.date(2026, 10, 12),  # Day of Indigenous Resistance
    dt.date(2026, 12, 24),  # Christmas Eve
    dt.date(2026, 12, 25),  # Christmas Day
    dt.date(2026, 12, 31),  # New Year's Eve
    # ── 2027 ──────────────────────────────────────────────────
    dt.date(2027, 1, 1),    # New Year's Day
    dt.date(2027, 3, 1),    # Carnival Monday
    dt.date(2027, 3, 2),    # Carnival Tuesday
    dt.date(2027, 4, 22),   # Holy Thursday
    dt.date(2027, 4, 23),   # Good Friday
    dt.date(2027, 4, 19),   # Declaration of Independence
    dt.date(2027, 5, 1),    # Labour Day
    dt.date(2027, 6, 24),   # Battle of Carabobo
    dt.date(2027, 7, 5),    # Independence Day
    dt.date(2027, 7, 24),   # Simon Bolivar's Birthday
    dt.date(2027, 10, 12),  # Day of Indigenous Resistance
    dt.date(2027, 12, 24),  # Christmas Eve
    dt.date(2027, 12, 25),  # Christmas Day
    dt.date(2027, 12, 31),  # New Year's Eve
})

# Banking-only holidays: days when banks close but are NOT national holidays.
# Includes bridge days and SUDEBAN-specific days.
_BANKING_ONLY_HOLIDAYS: frozenset[dt.date] = frozenset({
    # ── 2025 ──────────────────────────────────────────────────
    dt.date(2025, 3, 1),    # Pre-Carnival Saturday (some banks)
    dt.date(2025, 4, 14),   # Holy Monday (banking)
    dt.date(2025, 4, 15),   # Holy Tuesday (banking)
    dt.date(2025, 4, 16),   # Holy Wednesday (banking)
    dt.date(2025, 11, 1),   # All Saints' Day (banking)
    # ── 2026 ──────────────────────────────────────────────────
    dt.date(2026, 2, 14),   # Pre-Carnival Saturday
    dt.date(2026, 3, 30),   # Holy Monday
    dt.date(2026, 3, 31),   # Holy Tuesday
    dt.date(2026, 4, 1),    # Holy Wednesday
    dt.date(2026, 11, 1),   # All Saints' Day (banking)
    # ── 2027 ──────────────────────────────────────────────────
    dt.date(2027, 4, 19),   # Holy Monday
    dt.date(2027, 4, 20),   # Holy Tuesday
    dt.date(2027, 4, 21),   # Holy Wednesday
    dt.date(2027, 11, 1),   # All Saints' Day (banking)
})


# ─────────────────────────────────────────────────────────────
#  Pure classification functions
# ─────────────────────────────────────────────────────────────

def is_post_quincena(d: dt.date) -> bool:
    """Return True if ``d`` falls within the post-payment high-demand window.

    Ridery pays drivers on the 1st and 15th of each month.
    The 5 days after each payment date are considered 'post-quincena'
    (high demand period). Handles cross-month edge cases correctly.

    Examples
    --------
    >>> is_post_quincena(dt.date(2026, 1, 3))  # 3 days after Jan 1 pay day
    True
    >>> is_post_quincena(dt.date(2026, 1, 8))  # 7 days after — outside window
    False
    """
    for pay_day in _PAY_DAYS_OF_MONTH:
        for offset in range(1, _POST_QUINCENA_WINDOW + 1):
            # Same-month case
            try:
                pay_date = dt.date(d.year, d.month, pay_day)
                if d == pay_date + dt.timedelta(days=offset):
                    return True
            except ValueError:
                pass
            # Previous-month case (cross-month: pay date near end of prior month)
            try:
                if d.month == 1:
                    prev_pay = dt.date(d.year - 1, 12, pay_day)
                else:
                    import calendar as _cal
                    last_day = _cal.monthrange(d.year, d.month - 1)[1]
                    actual_pay = min(pay_day, last_day)
                    prev_pay = dt.date(d.year, d.month - 1, actual_pay)
                if d == prev_pay + dt.timedelta(days=offset):
                    return True
            except ValueError:
                pass
    return False


def is_national_holiday(d: dt.date) -> bool:
    """Return True if ``d`` is a Venezuelan national holiday."""
    return d in _NATIONAL_HOLIDAYS


def is_banking_holiday(d: dt.date) -> bool:
    """Return True if ``d`` is a banking-only holiday (NOT a national holiday).

    National holidays are a superset of banking holidays in terms of demand
    impact, so this function returns False for dates that are both.
    """
    return d in _BANKING_ONLY_HOLIDAYS


# ─────────────────────────────────────────────────────────────
#  DayContext — complete date classification
# ─────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class DayContext:
    """Complete classification of a calendar date for probability computation.

    Attributes
    ----------
    weekday : int
        Day of the week in Venezuelan convention (0=Sunday … 6=Saturday).
        Note: Python's ``date.weekday()`` uses Monday=0; we shift by +1 mod 7.
    is_post_quincena : bool
        True if the date falls within the high-demand post-payment window.
    is_holiday : bool
        True if the date is a Venezuelan national holiday.
    is_banking_holiday : bool
        True if the date is a banking-only holiday (not a national holiday).

    Key properties
    --------------
    bucket : str
        Primary context bucket for probability lookups.
        Priority: holiday > banking_holiday > post_quincena > normal
    fallback_bucket : str | None
        Bucket to fall back to when the primary bucket has insufficient
        historical data (fewer than MIN_BUCKET_DAYS observations).
    """

    weekday: int
    is_post_quincena: bool
    is_holiday: bool
    is_banking_holiday: bool

    @property
    def bucket(self) -> str:
        """Primary context bucket (priority order: holiday first)."""
        if self.is_holiday:
            return "holiday"
        if self.is_banking_holiday:
            return "banking_holiday"
        if self.is_post_quincena:
            return "post_quincena"
        return "normal"

    @property
    def fallback_bucket(self) -> str | None:
        """Next more general bucket when the primary has insufficient data.

        Returns None when already at the most general bucket ('normal').
        """
        b = self.bucket
        if b == "holiday":
            return "post_quincena" if self.is_post_quincena else "normal"
        if b == "banking_holiday":
            return "post_quincena" if self.is_post_quincena else "normal"
        if b == "post_quincena":
            return "normal"
        return None  # 'normal' has no fallback

    def as_dict(self) -> dict[str, str | int | bool]:
        """Serialize to a flat dict for inclusion in output rows."""
        return {
            "is_post_quincena": str(self.is_post_quincena).lower(),
            "is_holiday": str(self.is_holiday).lower(),
            "is_banking_holiday": str(self.is_banking_holiday).lower(),
            "context_bucket": self.bucket,
        }


def classify_date(d: dt.date) -> DayContext:
    """Return the complete context classification for a date.

    Converts Python's Monday=0 weekday convention to Venezuelan Sunday=0.

    Examples
    --------
    >>> classify_date(dt.date(2026, 2, 17))
    DayContext(weekday=2, is_post_quincena=False, is_holiday=True, is_banking_holiday=False)
    >>> classify_date(dt.date(2026, 2, 17)).bucket
    'holiday'
    """
    return DayContext(
        weekday=(d.weekday() + 1) % 7,          # Monday=0 → Sunday=0 (Venezuelan)
        is_post_quincena=is_post_quincena(d),
        is_holiday=is_national_holiday(d),
        is_banking_holiday=is_banking_holiday(d),
    )
