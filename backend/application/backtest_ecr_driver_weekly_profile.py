"""
backtest_ecr_driver_weekly_profile.py — Time-aware validation of ECR predictions.

Runs the same feature logic as the production pipeline as if ``--today`` were
the present, generates FORECAST_DAYS predictions, and compares them against
actual connection outcomes from Redshift.

Does NOT overwrite production CSV/JS outputs or modify predictions_history.db
unless explicitly requested via --save-history.

Usage:
    python -m application.backtest_ecr_driver_weekly_profile --today 2026-03-01
    python -m application.backtest_ecr_driver_weekly_profile --today 2026-03-01 --output-dir /tmp/backtest
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import sys
from collections import defaultdict
from pathlib import Path

CALIBRATION_BUCKETS = [
    (0.00, 0.10),
    (0.10, 0.20),
    (0.20, 0.30),
    (0.30, 0.40),
    (0.40, 0.50),
    (0.50, 0.60),
    (0.60, 0.70),
    (0.70, 0.80),
    (0.80, 0.90),
    (0.90, 1.01),
]


def _bucket_label(lo: float, hi: float) -> str:
    hi_display = 1.00 if hi > 1.0 else hi
    return f"{lo:.2f}–{hi_display:.2f}"


def _run_predictions(
    today: dt.date,
    hist_rows: list[dict],
    recent_rows: list[dict],
    hist_start: dt.date,
    hist_end: dt.date,
    recent_start: dt.date,
    recent_end: dt.date,
) -> list[dict]:
    """Run phases 1–3.5 and return adjusted raw_rows (no file I/O)."""
    from infrastructure.config.pipeline_params import DEFAULT_PARAMS
    from domain.services.prediction_engine import (
        apply_adjustments,
        blend_counts,
        build_counts,
        compute_activity_states,
        compute_days_since_last_connection,
        compute_driver_tenure,
        compute_rolling_rates,
        generate_forecast,
        recompute_summary,
    )

    params = DEFAULT_PARAMS

    hist_counts, hist_denoms = build_counts(hist_rows, hist_start, hist_end)
    recent_counts, recent_denoms = build_counts(recent_rows, recent_start, recent_end)
    counts, denoms = blend_counts(
        hist_counts, hist_denoms,
        recent_counts, recent_denoms,
        weight=params.recency_weight,
    )

    all_provider_ids = sorted(
        {int(r["provider_id"]) for r in hist_rows}
        | {int(r["provider_id"]) for r in recent_rows}
    )

    raw_rows, _ = generate_forecast(
        counts=counts,
        denoms=denoms,
        provider_ids=all_provider_ids,
        today=today,
        n_days=params.forecast_days,
        weekday_names=params.weekday_names,
        min_bucket_days=params.min_bucket_days,
    )

    activity_states = compute_activity_states(
        hist_rows=hist_rows,
        recent_rows=recent_rows,
        today=today,
        activity_window_days=params.activity_window_days,
        activity_threshold_active=params.activity_threshold_active,
        confidence_active=params.confidence_active,
        confidence_drifting=params.confidence_drifting,
        confidence_inactive=params.confidence_inactive,
    )
    rolling_rates = compute_rolling_rates(
        hist_rows=hist_rows,
        recent_rows=recent_rows,
        today=today,
        rolling_window_days=params.rolling_window_days,
    )
    driver_tenure = compute_driver_tenure(hist_rows, recent_rows)
    days_since = compute_days_since_last_connection(hist_rows, recent_rows, today)

    raw_rows = apply_adjustments(
        raw_rows=raw_rows,
        activity_states=activity_states,
        rolling_rates=rolling_rates,
        driver_tenure=driver_tenure,
        rolling_blend_weight=params.rolling_blend_weight,
        tenure_min_days=params.tenure_min_days,
        confidence_inactive=params.confidence_inactive,
        days_since_last_connection=days_since,
    )
    recompute_summary(raw_rows)
    return raw_rows


def _build_actuals(actual_rows: list[dict]) -> dict[tuple[int, str, int], int]:
    """Map (provider_id, forecast_date, hour) → 0/1 actual connection."""
    actuals: dict[tuple[int, str, int], int] = {}
    for row in actual_rows:
        pid = int(row["provider_id"])
        date = row["observed_date"]
        for hour in range(24):
            actuals[(pid, date, hour)] = int(row[f"hour_{hour}"])
    return actuals


def run_backtest(
    today: dt.date,
    output_dir: Path | None = None,
) -> dict:
    """Execute backtest for one historical anchor date."""
    from infrastructure.config.pipeline_params import DEFAULT_PARAMS
    from infrastructure.config.settings import get_settings
    from infrastructure.database.redshift_adapter import RedshiftAdapter

    params = DEFAULT_PARAMS
    settings = get_settings()
    repo = RedshiftAdapter(settings)

    hist_start = dt.date(today.year, 1, 1)
    hist_end = today - dt.timedelta(days=params.recency_window_days + 1)
    recent_start = today - dt.timedelta(days=params.recency_window_days)
    recent_end = today - dt.timedelta(days=1)
    no_hist_window = hist_end < hist_start

    forecast_dates = [today + dt.timedelta(days=i) for i in range(params.forecast_days)]
    forecast_end = forecast_dates[-1]

    print(f"[Backtest] anchor today={today}")
    if no_hist_window:
        print(f"  Historical : (empty)")
    else:
        print(f"  Historical : {hist_start} -> {hist_end}")
    print(f"  Recent     : {recent_start} -> {recent_end}")
    print(f"  Forecast   : {today} -> {forecast_end}")
    print(f"  Actuals    : {today} -> {forecast_end}")

    hist_rows: list[dict] = []
    if not no_hist_window:
        print("  Fetching historical features...")
        hist_rows = repo.fetch_daily_rows(hist_start, hist_end)
        print(f"    {len(hist_rows):,} rows")

    print("  Fetching recent features...")
    recent_rows = repo.fetch_daily_rows(recent_start, recent_end)
    print(f"    {len(recent_rows):,} rows")

    print("  Generating predictions...")
    raw_rows = _run_predictions(
        today=today,
        hist_rows=hist_rows,
        recent_rows=recent_rows,
        hist_start=hist_start,
        hist_end=hist_end,
        recent_start=recent_start,
        recent_end=recent_end,
    )

    print("  Fetching actual outcomes...")
    actual_rows = repo.fetch_daily_rows(today, forecast_end)
    actuals = _build_actuals(actual_rows)
    print(f"    {len(actual_rows):,} daily rows")

    joined: list[dict] = []
    brier_terms: list[float] = []
    bucket_acc: dict[str, dict] = defaultdict(
        lambda: {"count": 0, "sum_pred": 0.0, "sum_actual": 0.0}
    )
    hour_acc: dict[tuple[str, int], dict] = defaultdict(
        lambda: {"sum_pred": 0.0, "sum_actual": 0, "count": 0}
    )

    for row in raw_rows:
        pid = int(row["provider_id"])
        fdate = row["forecast_date"]
        hour = int(row["hour_of_day"])
        pred = float(row["probability_connected"])
        actual = actuals.get((pid, fdate, hour))
        if actual is None:
            continue

        brier_terms.append((pred - actual) ** 2)
        joined.append({
            "provider_id": pid,
            "forecast_date": fdate,
            "hour_of_day": hour,
            "probability_connected": f"{pred:.4f}",
            "probability_base": row.get("probability_base", ""),
            "actual_connected": actual,
            "error": f"{pred - actual:.4f}",
        })

        for lo, hi in CALIBRATION_BUCKETS:
            if lo <= pred < hi:
                label = _bucket_label(lo, hi)
                bucket_acc[label]["count"] += 1
                bucket_acc[label]["sum_pred"] += pred
                bucket_acc[label]["sum_actual"] += actual
                break

        hour_key = (fdate, hour)
        hour_acc[hour_key]["sum_pred"] += pred
        hour_acc[hour_key]["sum_actual"] += actual
        hour_acc[hour_key]["count"] += 1

    n = len(joined)
    brier = sum(brier_terms) / n if n else 0.0
    mean_pred = sum(float(r["probability_connected"]) for r in joined) / n if n else 0.0
    mean_actual = sum(r["actual_connected"] for r in joined) / n if n else 0.0

    calibration_rows = []
    for lo, hi in CALIBRATION_BUCKETS:
        label = _bucket_label(lo, hi)
        acc = bucket_acc[label]
        cnt = acc["count"]
        calibration_rows.append({
            "bucket": label,
            "count": cnt,
            "avg_predicted": round(acc["sum_pred"] / cnt, 4) if cnt else None,
            "actual_positive_rate": round(acc["sum_actual"] / cnt, 4) if cnt else None,
        })

    hour_rows = []
    for (fdate, hour), acc in sorted(hour_acc.items()):
        cnt = acc["count"]
        hour_rows.append({
            "forecast_date": fdate,
            "hour_of_day": hour,
            "driver_count": cnt,
            "expected_connected": round(acc["sum_pred"], 2),
            "actual_connected": acc["sum_actual"],
            "avg_predicted": round(acc["sum_pred"] / cnt, 4) if cnt else 0.0,
            "actual_rate": round(acc["sum_actual"] / cnt, 4) if cnt else 0.0,
        })

    summary = {
        "anchor_today": today.isoformat(),
        "forecast_start": today.isoformat(),
        "forecast_end": forecast_end.isoformat(),
        "joined_rows": n,
        "brier_score": round(brier, 6),
        "mean_predicted_probability": round(mean_pred, 4),
        "mean_actual_connection_rate": round(mean_actual, 4),
    }

    print("\n[Backtest summary]")
    for k, v in summary.items():
        print(f"  {k}: {v}")

    if output_dir is not None:
        output_dir.mkdir(parents=True, exist_ok=True)
        slug = f"{today.isoformat()}_to_{forecast_end.isoformat()}"

        pred_path = output_dir / f"backtest_predictions_{slug}.csv"
        cal_path = output_dir / f"backtest_calibration_{slug}.csv"
        sum_path = output_dir / f"backtest_summary_{slug}.csv"

        _write_csv(pred_path, joined, [
            "provider_id", "forecast_date", "hour_of_day",
            "probability_connected", "probability_base",
            "actual_connected", "error",
        ])
        _write_csv(cal_path, calibration_rows, [
            "bucket", "count", "avg_predicted", "actual_positive_rate",
        ])
        _write_csv(sum_path, [summary], list(summary.keys()))

        print(f"\n  [OK] {pred_path}")
        print(f"  [OK] {cal_path}")
        print(f"  [OK] {sum_path}")

    return summary


def _write_csv(path: Path, rows: list[dict], fieldnames: list[str]) -> None:
    with path.open("w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Backtest ECR driver weekly profile predictions (time-aware)"
    )
    parser.add_argument(
        "--today",
        required=True,
        help="Historical anchor date (YYYY-MM-DD) treated as pipeline 'today'.",
    )
    parser.add_argument(
        "--output-dir",
        default=None,
        help="Directory for backtest CSV outputs. Defaults to <data_dir>/backtest.",
    )
    args = parser.parse_args()

    try:
        anchor = dt.date.fromisoformat(args.today)
    except ValueError:
        print(f"Invalid --today date: {args.today}")
        sys.exit(1)

    out_dir: Path | None
    if args.output_dir:
        out_dir = Path(args.output_dir)
    else:
        from infrastructure.config.settings import get_settings
        out_dir = get_settings().data_dir / "backtest"

    run_backtest(anchor, output_dir=out_dir)
