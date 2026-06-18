"""
prediction_engine.py — Core prediction algorithms for the ECR driver pipeline.

This module contains all pure prediction logic extracted from the original
generate_ecr_driver_weekly_profile.py. No I/O of any kind. All parameters
that were previously global constants are passed as explicit arguments.

Pipeline overview
-----------------
Phase 1 · Historical base
    Raw daily rows → build_counts() → (counts, denoms)

Phase 2 · Recency blend
    Apply blend_counts() to weight recent observations more heavily.
    Formula (Bayesian pseudo-count):
        P = (hist_count + W * recent_count) / (hist_denom + W * recent_denom)

Phase 3 · 5-day forecast
    generate_forecast() → raw_rows per (driver, date, hour)

Phase 3.5 · Behavioral adjustments
    1. Rolling blend     — 25% recent 14-day rate + 75% historical
    2. Tenure smoothing  — blend new drivers toward the group average
    3. Activity scaling  — multiply by confidence factor (active/drifting/inactive)
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from typing import TYPE_CHECKING

from domain.models.day_context import DayContext, classify_date

if TYPE_CHECKING:
    pass

# ─────────────────────────────────────────────────────────────
#  Type aliases
# ─────────────────────────────────────────────────────────────

CountsKey  = tuple[int, int, str, int]   # (provider_id, weekday, bucket, hour)
DenomsKey  = tuple[int, int, str]        # (provider_id, weekday, bucket)
CountsDict = dict[CountsKey, float]
DenomsDict = dict[DenomsKey, float]


# ─────────────────────────────────────────────────────────────
#  Phase 1 & 2 — Count building and blending
# ─────────────────────────────────────────────────────────────

def build_counts(
    daily_rows: list[dict],
    start_date: dt.date,
    end_date: dt.date,
) -> tuple[CountsDict, DenomsDict]:
    """Build raw connection counts from daily rows.

    Parameters
    ----------
    daily_rows : list[dict]
        Output of the SQL extraction: one row per (driver, day).
        Each row has keys: provider_id, observed_date, hour_0 … hour_23.
    start_date : dt.date
        Start of the date range (inclusive). Used to compute denominators
        for ALL calendar days in the range, even if no driver was seen.
    end_date : dt.date
        End of the date range (inclusive).

    Returns
    -------
    counts : CountsDict
        Number of days each (driver, weekday, bucket, hour) had a connection.
    denoms : DenomsDict
        Eligible calendar days per (driver, weekday, bucket) — the probability
        denominator. Days before a driver's first observed date are excluded so
        new drivers are not penalized with artificial non-connection days.
    """
    # Build (driver, date) → [hour_0, ..., hour_23] lookup
    connected_map: dict[tuple[int, dt.date], list[int]] = {}
    first_observed_date_by_driver: dict[int, dt.date] = {}
    for row in daily_rows:
        pid  = int(row["provider_id"])
        date = dt.date.fromisoformat(row["observed_date"])
        connected_map[(pid, date)] = [int(row[f"hour_{h}"]) for h in range(24)]
        if pid not in first_observed_date_by_driver or date < first_observed_date_by_driver[pid]:
            first_observed_date_by_driver[pid] = date

    provider_ids: set[int] = {int(r["provider_id"]) for r in daily_rows}

    counts: CountsDict = defaultdict(int)
    denoms: DenomsDict = defaultdict(int)

    current = start_date
    while current <= end_date:
        ctx = classify_date(current)

        for pid in provider_ids:
            first_obs = first_observed_date_by_driver.get(pid)
            if first_obs is None or current < first_obs:
                continue

            denoms[(pid, ctx.weekday, ctx.bucket)] += 1
            hours = connected_map.get((pid, current), [0] * 24)
            for hour in range(24):
                if hours[hour]:
                    counts[(pid, ctx.weekday, ctx.bucket, hour)] += 1

        current += dt.timedelta(days=1)

    return dict(counts), dict(denoms)


def blend_counts(
    hist_counts: CountsDict,
    hist_denoms: DenomsDict,
    recent_counts: CountsDict,
    recent_denoms: DenomsDict,
    weight: float,
) -> tuple[CountsDict, DenomsDict]:
    """Blend historical and recent counts using Bayesian pseudo-counting.

    Each recent observation is multiplied by ``weight``, making it count
    as if it were ``weight`` historical observations. This amplifies recent
    signal without discarding the longer historical baseline.

    Formula
    -------
    P(driver, weekday, bucket, hour) =
        (hist_count + weight × recent_count) /
        (hist_denom + weight × recent_denom)

    Parameters
    ----------
    hist_counts, hist_denoms : CountsDict, DenomsDict
        Counts and denominators from the historical date range.
    recent_counts, recent_denoms : CountsDict, DenomsDict
        Counts and denominators from the recent date range.
    weight : float
        Amplification factor for recent observations (typically 5).

    Returns
    -------
    tuple[CountsDict, DenomsDict]
        Blended counts and denominators ready for probability computation.
    """
    all_count_keys = set(hist_counts) | set(recent_counts)
    blended_counts: CountsDict = {
        k: hist_counts.get(k, 0) + weight * recent_counts.get(k, 0)
        for k in all_count_keys
    }

    all_denom_keys = set(hist_denoms) | set(recent_denoms)
    blended_denoms: DenomsDict = {
        k: hist_denoms.get(k, 0) + weight * recent_denoms.get(k, 0)
        for k in all_denom_keys
    }

    return blended_counts, blended_denoms


def _lookup_prob(
    counts: CountsDict,
    denoms: DenomsDict,
    pid: int,
    ctx: DayContext,
    hour: int,
    min_bucket_days: int,
) -> tuple[float, str]:
    """Return (probability, used_bucket) for a single (driver, context, hour).

    Falls back to the next more general bucket when the primary bucket has
    fewer than ``min_bucket_days`` historical days, preventing unstable
    estimates from sparse data.

    Parameters
    ----------
    counts, denoms : CountsDict, DenomsDict
        Blended counts and denominators from blend_counts().
    pid : int
        Driver provider_id.
    ctx : DayContext
        Classification of the forecast date.
    hour : int
        Hour of day (0-23).
    min_bucket_days : int
        Minimum required denominator to use the primary bucket.

    Returns
    -------
    tuple[float, str]
        (probability rounded to 4 decimal places, bucket actually used)
    """
    bucket = ctx.bucket
    denom  = denoms.get((pid, ctx.weekday, bucket), 0)

    # Fall back to next bucket if primary has insufficient historical data
    if denom < min_bucket_days:
        fallback = ctx.fallback_bucket
        if fallback is not None:
            fb_denom = denoms.get((pid, ctx.weekday, fallback), 0)
            if fb_denom >= min_bucket_days:
                bucket = fallback
                denom  = fb_denom

    count = counts.get((pid, ctx.weekday, bucket, hour), 0)
    prob  = round(count / denom, 4) if denom > 0 else 0.0
    return prob, bucket


# ─────────────────────────────────────────────────────────────
#  Phase 3 — 5-day forecast generation
# ─────────────────────────────────────────────────────────────

def generate_forecast(
    counts: CountsDict,
    denoms: DenomsDict,
    provider_ids: list[int],
    today: dt.date,
    n_days: int,
    weekday_names: tuple[str, ...],
    min_bucket_days: int,
) -> tuple[list[dict], list[dict]]:
    """Generate per-driver hourly probability rows for the next n_days days.

    Always includes ``today`` as the first day. If the pipeline runs on
    consecutive days, overlapping days are recomputed with the most up-to-date
    blended data.

    Parameters
    ----------
    counts, denoms : CountsDict, DenomsDict
        Blended counts and denominators.
    provider_ids : list[int]
        Sorted list of all driver provider_ids to forecast.
    today : dt.date
        The reference date (first forecast day).
    n_days : int
        Number of days to forecast (including today).
    weekday_names : tuple[str, ...]
        Day names indexed by Venezuelan weekday number (0=Sunday).
    min_bucket_days : int
        Minimum historical days needed to trust a bucket (passed to _lookup_prob).

    Returns
    -------
    raw_rows : list[dict]
        One row per (driver, date, hour). ~5 × N_drivers × 24 rows.
    summary_rows : list[dict]
        Fleet average probability per (date, hour).
    """
    forecast_dates = [today + dt.timedelta(days=i) for i in range(n_days)]

    raw_rows: list[dict] = []
    summary_acc: dict[tuple[str, int], dict] = defaultdict(
        lambda: {"sum_prob": 0.0, "count": 0}
    )

    for fdate in forecast_dates:
        ctx = classify_date(fdate)

        for pid in provider_ids:
            for hour in range(24):
                prob, used_bucket = _lookup_prob(counts, denoms, pid, ctx, hour, min_bucket_days)

                raw_rows.append({
                    "provider_id":        pid,
                    "forecast_date":      fdate.isoformat(),
                    "weekday_num":        ctx.weekday,
                    "weekday_name":       weekday_names[ctx.weekday],
                    "hour_of_day":        hour,
                    **ctx.as_dict(),      # is_post_quincena, is_holiday, is_banking_holiday, context_bucket
                    "used_bucket":        used_bucket,
                    "probability_connected": f"{prob:.4f}",
                })

                key = (fdate.isoformat(), hour)
                summary_acc[key]["sum_prob"] += prob
                summary_acc[key]["count"]    += 1

    summary_rows: list[dict] = []
    for fdate in forecast_dates:
        ctx = classify_date(fdate)
        for hour in range(24):
            key = (fdate.isoformat(), hour)
            acc = summary_acc[key]
            avg_prob = round(acc["sum_prob"] / acc["count"], 4) if acc["count"] else 0.0
            summary_rows.append({
                "forecast_date":              fdate.isoformat(),
                "weekday_num":                ctx.weekday,
                "weekday_name":               weekday_names[ctx.weekday],
                "hour_of_day":                hour,
                **ctx.as_dict(),
                "avg_probability_connected":  f"{avg_prob:.4f}",
                "ecr_driver_count":           acc["count"],
                "expected_connected_drivers": f"{acc['sum_prob']:.2f}",
            })

    return raw_rows, summary_rows


# ─────────────────────────────────────────────────────────────
#  Phase 3.5 — Behavioral adjustments
# ─────────────────────────────────────────────────────────────

def _build_recent_map(
    hist_rows: list[dict],
    recent_rows: list[dict],
    today: dt.date,
    window: int,
) -> dict[tuple[int, dt.date], list[int]]:
    """Build a (pid, date) → [hour_0..hour_23] map for the last ``window`` days.

    Parameters
    ----------
    hist_rows, recent_rows : list[dict]
        Raw daily rows from both historical and recent Redshift extractions.
    today : dt.date
        Reference date; only dates >= (today - window) are included.
    window : int
        Number of days to look back.

    Returns
    -------
    dict mapping (provider_id, observed_date) to a list of 24 binary hour flags.
    """
    cutoff = today - dt.timedelta(days=window)
    result: dict[tuple[int, dt.date], list[int]] = {}
    for row in hist_rows + recent_rows:
        d = dt.date.fromisoformat(row["observed_date"])
        if d >= cutoff:
            pid = int(row["provider_id"])
            result[(pid, d)] = [int(row[f"hour_{h}"]) for h in range(24)]
    return result


def compute_activity_states(
    hist_rows: list[dict],
    recent_rows: list[dict],
    today: dt.date,
    activity_window_days: int,
    activity_threshold_active: int,
    confidence_active: float,
    confidence_drifting: float,
    confidence_inactive: float,
) -> dict[int, dict]:
    """Classify each driver by connection frequency over the last N days.

    Classification rules:
    - active   : >= activity_threshold_active days connected in the window
    - drifting : 1 to (threshold-1) days connected
    - inactive : 0 days connected

    Parameters
    ----------
    hist_rows, recent_rows : list[dict]
        Raw daily rows from both extraction phases.
    today : dt.date
        Reference date for the lookback window.
    activity_window_days : int
        Lookback window in days (typically 14).
    activity_threshold_active : int
        Minimum active days to classify as 'active' (typically 4).
    confidence_active, confidence_drifting, confidence_inactive : float
        Probability multipliers for each activity state.

    Returns
    -------
    dict[int, dict]
        provider_id → {state, confidence, days_active_14d}
    """
    window_map = _build_recent_map(hist_rows, recent_rows, today, activity_window_days)

    driver_active_days: dict[int, set[dt.date]] = defaultdict(set)
    for (pid, d), hours in window_map.items():
        if any(hours):
            driver_active_days[pid].add(d)

    all_pids = {int(r["provider_id"]) for r in hist_rows + recent_rows}
    result: dict[int, dict] = {}
    for pid in all_pids:
        n = len(driver_active_days.get(pid, set()))
        if n >= activity_threshold_active:
            state, conf = "active", confidence_active
        elif n >= 1:
            state, conf = "drifting", confidence_drifting
        else:
            state, conf = "inactive", confidence_inactive
        result[pid] = {"state": state, "confidence": conf, "days_active_14d": n}
    return result


def compute_rolling_rates(
    hist_rows: list[dict],
    recent_rows: list[dict],
    today: dt.date,
    rolling_window_days: int,
) -> dict[tuple[int, int], float]:
    """Compute per-(driver, hour) connection rate over the last N days.

    Deliberately ignores day-of-week to capture whether a driver has been
    active during a specific hourly block recently, regardless of which day.

    Parameters
    ----------
    hist_rows, recent_rows : list[dict]
        Raw daily rows from both extraction phases.
    today : dt.date
        Reference date for the lookback window.
    rolling_window_days : int
        Lookback window in days (typically 14).

    Returns
    -------
    dict[(provider_id, hour), float]
        Connection rate per hour using eligible calendar days in the window as
        the denominator (not only days with a Redshift row).
    """
    window_map = _build_recent_map(hist_rows, recent_rows, today, rolling_window_days)
    window_floor = today - dt.timedelta(days=rolling_window_days)

    hour_counts: dict[tuple[int, int], int] = defaultdict(int)
    first_recent_observed: dict[int, dt.date] = {}

    for (pid, d), hours in window_map.items():
        if pid not in first_recent_observed or d < first_recent_observed[pid]:
            first_recent_observed[pid] = d
        for h, connected in enumerate(hours):
            if connected:
                hour_counts[(pid, h)] += 1

    rates: dict[tuple[int, int], float] = {}
    for pid, first_obs in first_recent_observed.items():
        eligible_days = min(
            rolling_window_days,
            (today - max(first_obs, window_floor)).days,
        )
        if eligible_days <= 0:
            continue
        for hour, count in ((h, hour_counts.get((pid, h), 0)) for h in range(24)):
            rates[(pid, hour)] = count / eligible_days

    return rates


def compute_driver_tenure(
    hist_rows: list[dict],
    recent_rows: list[dict],
) -> dict[int, int]:
    """Count total active days per driver across all available historical data.

    A day counts as active if the driver was connected in at least one hour.

    Parameters
    ----------
    hist_rows, recent_rows : list[dict]
        Raw daily rows from both extraction phases.

    Returns
    -------
    dict[int, int]
        provider_id → number of days with at least one connection hour.
    """
    days: dict[int, set[str]] = defaultdict(set)
    for row in hist_rows + recent_rows:
        pid = int(row["provider_id"])
        if any(int(row[f"hour_{h}"]) for h in range(24)):
            days[pid].add(row["observed_date"])
    return {pid: len(d) for pid, d in days.items()}


def compute_days_since_last_connection(
    hist_rows: list[dict],
    recent_rows: list[dict],
    today: dt.date,
) -> dict[int, int]:
    """Compute elapsed days since each driver's last connection.

    Returns 999 for drivers who have never connected in the available data.

    Parameters
    ----------
    hist_rows, recent_rows : list[dict]
        Raw daily rows from both extraction phases.
    today : dt.date
        Reference date for computing elapsed days.

    Returns
    -------
    dict[int, int]
        provider_id → days since last connected date.
    """
    last_seen: dict[int, dt.date] = {}
    for row in hist_rows + recent_rows:
        pid = int(row["provider_id"])
        d   = dt.date.fromisoformat(row["observed_date"])
        if any(int(row[f"hour_{h}"]) for h in range(24)):
            if pid not in last_seen or d > last_seen[pid]:
                last_seen[pid] = d
    return {
        pid: (today - last_date).days
        for pid, last_date in last_seen.items()
    }


def _parse_bool_flag(value: object) -> bool:
    """Parse Redshift/string boolean flags ('1', 'true', etc.)."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value != 0
    return str(value or "").strip().lower() in {"1", "true", "t", "yes"}


def extract_mongo_ids(
    hist_rows: list[dict],
    recent_rows: list[dict],
) -> dict[int, str]:
    """Build a provider_id → mongo_id mapping from raw rows.

    Uses recent_rows as the primary source (fresher), with hist_rows as
    fallback for drivers that only appear in historical data.

    Parameters
    ----------
    hist_rows, recent_rows : list[dict]
        Raw daily rows. recent_rows values overwrite hist_rows for the same pid.

    Returns
    -------
    dict[int, str]
        provider_id → Braze external user ID (mongo_id).
    """
    mongo_ids, _, _cities = extract_driver_metadata(hist_rows, recent_rows)
    return mongo_ids


def extract_driver_metadata(
    hist_rows: list[dict],
    recent_rows: list[dict],
) -> tuple[dict[int, str], dict[int, bool], dict[int, str]]:
    """Build provider_id → mongo_id, is_ecr, and city maps from raw rows.

    City is lowercased and taken from the most recent row that has a non-empty
    value (recent_rows processed last so they win over hist_rows).

    Returns
    -------
    tuple[dict[int, str], dict[int, bool], dict[int, str]]
        (mongo_ids, is_ecr, cities)
    """
    mongo_ids: dict[int, str] = {}
    is_ecr: dict[int, bool] = {}
    cities: dict[int, str] = {}
    for row in hist_rows + recent_rows:
        pid = int(row["provider_id"])
        mid = row.get("mongo_id", "")
        if mid:
            mongo_ids[pid] = mid
        if "is_ecr" in row:
            is_ecr[pid] = _parse_bool_flag(row.get("is_ecr"))
        city_raw = (row.get("city") or "").strip().lower()
        if city_raw:
            cities[pid] = city_raw
    return mongo_ids, is_ecr, cities


def apply_adjustments(
    raw_rows: list[dict],
    activity_states: dict[int, dict],
    rolling_rates: dict[tuple[int, int], float],
    driver_tenure: dict[int, int],
    rolling_blend_weight: float,
    tenure_min_days: int,
    confidence_inactive: float,
    days_since_last_connection: dict[int, int] | None = None,
) -> list[dict]:
    """Apply three sequential behavioral adjustments to forecast rows.

    Adjustment order:
    1. Rolling blend     — corrects the base probability with recent hourly rates
    2. Tenure smoothing  — blends new drivers toward the group average
    3. Activity scaling  — multiplies by confidence based on 14-day activity state

    The original ``probability_connected`` is preserved as ``probability_base``
    for audit and calibration purposes.

    Parameters
    ----------
    raw_rows : list[dict]
        Unadjusted forecast rows from generate_forecast().
    activity_states : dict[int, dict]
        Output of compute_activity_states().
    rolling_rates : dict[(int, int), float]
        Output of compute_rolling_rates().
    driver_tenure : dict[int, int]
        Output of compute_driver_tenure().
    rolling_blend_weight : float
        Weight for the rolling rate component (typically 0.25).
    tenure_min_days : int
        Days of history needed for full individual weight (typically 21).
    confidence_inactive : float
        Fallback confidence for drivers not found in activity_states.
    days_since_last_connection : dict[int, int] | None
        Output of compute_days_since_last_connection(). Optional audit field.

    Returns
    -------
    list[dict]
        Adjusted rows with added fields:
        probability_base, rolling_rate_14d, probability_after_rolling,
        group_prior_probability, tenure_weight, probability_after_tenure,
        activity_multiplier, days_since_last_connection, activity_state,
        activity_confidence, days_active_14d, driver_tenure_days.
    """
    # Pre-compute group average per (date, hour) over active drivers — used as
    # the blend target for new drivers with insufficient history.
    group_sum: dict[tuple[str, int], float] = defaultdict(float)
    group_cnt: dict[tuple[str, int], int]   = defaultdict(int)
    for row in raw_rows:
        pid = int(row["provider_id"])
        if activity_states.get(pid, {}).get("state") == "active":
            key = (row["forecast_date"], int(row["hour_of_day"]))
            group_sum[key] += float(row["probability_connected"])
            group_cnt[key] += 1
    group_avg = {
        k: group_sum[k] / group_cnt[k]
        for k in group_sum if group_cnt[k] > 0
    }

    days_since = days_since_last_connection or {}

    adjusted: list[dict] = []
    for row in raw_rows:
        pid   = int(row["provider_id"])
        hour  = int(row["hour_of_day"])
        fdate = row["forecast_date"]
        p_base = float(row["probability_connected"])

        # 1 · Rolling blend: mix historical prob with recent hourly rate
        p_roll = rolling_rates.get((pid, hour), 0.0)
        p_after_rolling = (1 - rolling_blend_weight) * p_base + rolling_blend_weight * p_roll

        # 2 · Tenure smoothing: blend new drivers toward the active group average
        tenure = driver_tenure.get(pid, 0)
        tenure_weight = min(1.0, tenure / tenure_min_days)   # 0.0 = new, 1.0 = veteran
        p_grp = group_avg.get((fdate, hour), p_after_rolling)
        p_after_tenure = tenure_weight * p_after_rolling + (1 - tenure_weight) * p_grp

        # 3 · Activity confidence: scale by driver's recent activity state
        act = activity_states.get(
            pid,
            {"state": "inactive", "confidence": confidence_inactive, "days_active_14d": 0},
        )
        activity_multiplier = act["confidence"]
        p_final = round(p_after_tenure * activity_multiplier, 4)

        new_row = dict(row)
        new_row["probability_base"]           = row["probability_connected"]
        new_row["rolling_rate_14d"]           = f"{p_roll:.4f}"
        new_row["probability_after_rolling"] = f"{p_after_rolling:.4f}"
        new_row["group_prior_probability"]  = f"{p_grp:.4f}"
        new_row["tenure_weight"]              = f"{tenure_weight:.4f}"
        new_row["probability_after_tenure"]   = f"{p_after_tenure:.4f}"
        new_row["activity_multiplier"]        = f"{activity_multiplier:.2f}"
        new_row["days_since_last_connection"] = days_since.get(pid, 999)
        new_row["probability_connected"]      = f"{p_final:.4f}"
        new_row["activity_state"]             = act["state"]
        new_row["activity_confidence"]        = f"{activity_multiplier:.2f}"
        new_row["days_active_14d"]            = act["days_active_14d"]
        new_row["driver_tenure_days"]         = tenure
        adjusted.append(new_row)

    return adjusted


def recompute_summary(raw_rows: list[dict]) -> list[dict]:
    """Recompute fleet-level summary rows from already-adjusted raw_rows.

    Called after apply_adjustments() to produce summary statistics that
    reflect the final adjusted probabilities.

    Parameters
    ----------
    raw_rows : list[dict]
        Adjusted prediction rows.

    Returns
    -------
    list[dict]
        One row per (forecast_date, hour) with fleet average and total.
    """
    acc: dict[tuple[str, int], dict] = defaultdict(
        lambda: {"sum_prob": 0.0, "count": 0, "ref": None}
    )
    for row in raw_rows:
        key = (row["forecast_date"], int(row["hour_of_day"]))
        acc[key]["sum_prob"] += float(row["probability_connected"])
        acc[key]["count"]    += 1
        if acc[key]["ref"] is None:
            acc[key]["ref"] = row

    summary: list[dict] = []
    for (fdate, hour), v in sorted(acc.items()):
        ref = v["ref"]
        avg = round(v["sum_prob"] / v["count"], 4) if v["count"] else 0.0
        summary.append({
            "forecast_date":              fdate,
            "weekday_num":                ref["weekday_num"],
            "weekday_name":               ref["weekday_name"],
            "hour_of_day":                hour,
            "is_post_quincena":           ref["is_post_quincena"],
            "is_holiday":                 ref["is_holiday"],
            "is_banking_holiday":         ref["is_banking_holiday"],
            "context_bucket":             ref["context_bucket"],
            "avg_probability_connected":  f"{avg:.4f}",
            "ecr_driver_count":           v["count"],
            "expected_connected_drivers": f"{v['sum_prob']:.2f}",
        })
    return summary


def compute_rain_sensitivity(
    hist_rows: list[dict],
    recent_rows: list[dict],
    rain_map: dict[tuple, dict],
    caracas_driver_ids: set[int],
    min_rain_samples: int = 20,
) -> dict[int, dict]:
    """Compute per-driver rain sensitivity for Caracas drivers only.

    For each Caracas driver, iterates over every observed (date, hour) slot
    and classifies it as rainy or dry using the city-wide ``rain_map``.
    Drivers with fewer than ``min_rain_samples`` in either category receive
    ``sensitivity = None`` to flag insufficient data.

    Parameters
    ----------
    hist_rows, recent_rows : list[dict]
        Raw daily rows from Redshift. Each row has ``observed_date`` and
        ``hour_0`` … ``hour_23`` fields.
    rain_map : dict[(date, int), dict]
        Output of ``fetch_caracas_hourly_rain_sync``.
        Keys: (local_date, local_hour). Values include ``is_rainy``.
    caracas_driver_ids : set[int]
        Set of provider_ids whose city is 'caracas'. Only these are processed.
    min_rain_samples : int
        Minimum rainy (and dry) slots required to compute a reliable estimate.
        Below this threshold ``sensitivity`` is set to ``None``.

    Returns
    -------
    dict[int, dict]
        provider_id → {sensitivity: float | None, samples: int,
                        rainy_slots: int, dry_slots: int,
                        rate_rainy: float | None, rate_dry: float | None}
        Only Caracas drivers are included.
    """
    import datetime as _dt

    # Accumulate per-driver (date, hour) observations
    # connected_map[(pid, date)] = [h0..h23]
    connected_map: dict[tuple[int, _dt.date], list[int]] = {}
    for row in hist_rows + recent_rows:
        pid = int(row["provider_id"])
        if pid not in caracas_driver_ids:
            continue
        d = _dt.date.fromisoformat(row["observed_date"])
        connected_map[(pid, d)] = [int(row[f"hour_{h}"]) for h in range(24)]

    result: dict[int, dict] = {}
    # Group by driver
    driver_dates: dict[int, set[_dt.date]] = {}
    for (pid, d) in connected_map:
        driver_dates.setdefault(pid, set()).add(d)

    for pid in caracas_driver_ids:
        dates = driver_dates.get(pid)
        if not dates:
            result[pid] = {"sensitivity": None, "samples": 0,
                           "rainy_slots": 0, "dry_slots": 0,
                           "rate_rainy": None, "rate_dry": None}
            continue

        rainy_connected = 0
        rainy_total     = 0
        dry_connected   = 0
        dry_total       = 0

        for d in dates:
            hours = connected_map.get((pid, d), [0] * 24)
            for h in range(24):
                slot = rain_map.get((d, h))
                if slot is None:
                    continue  # no climate data for this slot — skip
                if slot["is_rainy"]:
                    rainy_total += 1
                    rainy_connected += hours[h]
                else:
                    dry_total += 1
                    dry_connected += hours[h]

        samples = min(rainy_total, dry_total)

        if rainy_total < min_rain_samples or dry_total < min_rain_samples:
            sensitivity  = None
            rate_rainy   = None
            rate_dry     = None
        else:
            rate_rainy   = rainy_connected / rainy_total
            rate_dry     = dry_connected   / dry_total
            sensitivity  = round(rate_rainy - rate_dry, 4)

        result[pid] = {
            "sensitivity":  sensitivity,
            "samples":      samples,
            "rainy_slots":  rainy_total,
            "dry_slots":    dry_total,
            "rate_rainy":   round(rate_rainy, 4) if rate_rainy is not None else None,
            "rate_dry":     round(rate_dry, 4)   if rate_dry   is not None else None,
        }

    return result


def compute_driver_schedules(
    raw_rows: list[dict],
    schedule_blocks: tuple[tuple[str, tuple[int, ...]], ...],
    schedule_indet_threshold: float,
) -> dict[str, str]:
    """Classify each driver into a dominant shift block.

    Assignment logic: each driver is assigned to the block with the highest
    average connection probability across all forecast days. A driver is
    classified as 'Undetermined' only if their overall average probability
    across all 24 hours falls below ``schedule_indet_threshold`` (practically
    inactive driver).

    Parameters
    ----------
    raw_rows : list[dict]
        Adjusted prediction rows (after apply_adjustments).
    schedule_blocks : tuple[tuple[str, tuple[int, ...]], ...]
        Sequence of (block_name, hour_tuple) pairs defining the shift blocks.
    schedule_indet_threshold : float
        Minimum average probability to assign a block (below → 'Undetermined').

    Returns
    -------
    dict[str, str]
        str(provider_id) → block name
    """
    hour_sums: dict[str, dict[int, list[float]]] = {}
    for row in raw_rows:
        pid = str(row["provider_id"])
        h   = int(row["hour_of_day"])
        p   = float(row["probability_connected"])
        if pid not in hour_sums:
            hour_sums[pid] = {}
        hour_sums[pid].setdefault(h, []).append(p)

    result: dict[str, str] = {}
    for pid, h_data in hour_sums.items():
        h_avg = {h: sum(v) / len(v) for h, v in h_data.items()}
        total_avg = sum(h_avg.values()) / 24

        if total_avg < schedule_indet_threshold:
            result[pid] = "Undetermined"
            continue

        block_scores = {
            name: sum(h_avg.get(h, 0.0) for h in hours) / len(hours)
            for name, hours in schedule_blocks
        }
        result[pid] = max(block_scores, key=block_scores.get)

    return result
