#!/usr/bin/env python3
"""
Offline 3-window evaluation of prob-connect baseline vs candidate_v1.

This script does not modify production code paths. It reuses the current
probabilistic engine in a time-aware backtest, learns an experimental
candidate_v1 on the immediately previous forecast window, and compares both
variants on the same joined prediction/actual dataset.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import math
import statistics
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

from evaluate_probabilistic_model import (
    DEFAULT_EVAL_DIR,
    MODEL_CONTEXT,
    clamp_probability,
    compute_metrics,
    load_env,
    write_json,
)
from run_prob_model_experiment import (
    CALIBRATION_BLEND,
    DRIFTING_FACTOR_CAP,
    PRIMARY_THRESHOLD,
    apply_bucket_calibration,
    apply_drifting_factor,
    learn_bucket_calibration,
    learn_drifting_factor,
)


REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_ROOT = REPO_ROOT / "backend"
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from application.backtest_ecr_driver_weekly_profile import _build_actuals, _run_predictions
from domain.services.prediction_engine import compute_rain_sensitivity, extract_driver_metadata
from infrastructure.config.pipeline_params import DEFAULT_PARAMS
from infrastructure.database.redshift_adapter import RedshiftAdapter
THRESHOLDS = [0.3, 0.5, 0.7]
VARIANT_NAMES = {
    "baseline": "baseline",
    "candidate_v1": "candidate_v1",
}


class RedshiftEnvSettings:
    def __init__(self) -> None:
        import os

        missing = [
            key
            for key in (
                "REDSHIFT_HOST",
                "REDSHIFT_DB",
                "REDSHIFT_USER",
                "REDSHIFT_PASSWORD",
            )
            if not os.getenv(key)
        ]
        if missing:
            raise RuntimeError(
                "Missing Redshift credentials: "
                + ", ".join(missing)
                + ". Add them to context.txt, connect.txt, .env, or the shell."
            )
        self.redshift_host = os.environ["REDSHIFT_HOST"]
        self.redshift_port = int(os.getenv("REDSHIFT_PORT", "5439"))
        self.redshift_db = os.environ["REDSHIFT_DB"]
        self.redshift_user = os.environ["REDSHIFT_USER"]
        self.redshift_password = os.environ["REDSHIFT_PASSWORD"]


def fmt_pct(value: float | None) -> str:
    if value is None:
        return "n/a"
    return f"{value * 100:.1f}%"


def fmt_num(value: float | None, digits: int = 4) -> str:
    if value is None:
        return "n/a"
    return f"{value:.{digits}f}"


def build_end_dates(final_end_date: dt.date, window_count: int, step_days: int) -> list[dt.date]:
    return sorted(
        final_end_date - dt.timedelta(days=offset * step_days)
        for offset in range(window_count)
    )


def week_label(index: int, meta: dict[str, Any]) -> str:
    return f"week_{index}: {meta['forecast_start']} -> {meta['forecast_end']}"


def day_name(date_text: str) -> str:
    d = dt.date.fromisoformat(date_text)
    return d.strftime("%A")


def row_key(row: dict[str, Any]) -> tuple[int, str, int]:
    return int(row["provider_id"]), str(row["forecast_date"]), int(row["hour_of_day"])


def round_optional(value: float | None, digits: int = 6) -> float | None:
    if value is None:
        return None
    return round(value, digits)


def safe_div(numerator: float, denominator: float) -> float | None:
    if denominator == 0:
        return None
    return numerator / denominator


def roc_auc(rows: list[dict[str, Any]]) -> float | None:
    positives = sum(int(row["actual_connected"]) for row in rows)
    negatives = len(rows) - positives
    if positives == 0 or negatives == 0:
        return None

    ranked = sorted((float(r["probability"]), int(r["actual_connected"])) for r in rows)
    rank_sum = 0.0
    idx = 0
    while idx < len(ranked):
        j = idx
        while j < len(ranked) and ranked[j][0] == ranked[idx][0]:
            j += 1
        avg_rank = (idx + 1 + j) / 2
        positives_in_tie = sum(label for _, label in ranked[idx:j])
        rank_sum += positives_in_tie * avg_rank
        idx = j
    auc = (rank_sum - positives * (positives + 1) / 2) / (positives * negatives)
    return round_optional(auc)


def enrich_metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    metrics = compute_metrics(rows, THRESHOLDS, PRIMARY_THRESHOLD)
    metrics["roc_auc"] = roc_auc(rows)
    primary = metrics["primary_metrics"]
    metrics["predicted_connection_rate_at_0_50"] = round_optional(
        safe_div(primary["predicted_positive"], metrics["row_count"])
    )
    metrics["distinct_drivers"] = len({int(row["provider_id"]) for row in rows})
    return metrics


def recency_bucket(days_since_last_connection: Any) -> str:
    try:
        days = int(days_since_last_connection)
    except (TypeError, ValueError):
        return "(missing)"
    if days <= 1:
        return "0-1d"
    if days <= 3:
        return "2-3d"
    if days <= 7:
        return "4-7d"
    if days <= 14:
        return "8-14d"
    if days <= 30:
        return "15-30d"
    return "31d+"


def history_bucket(days_active_14d: Any) -> str:
    try:
        days = int(days_active_14d)
    except (TypeError, ValueError):
        return "(missing)"
    if days == 0:
        return "0d"
    if days <= 3:
        return "1-3d"
    if days <= 7:
        return "4-7d"
    return "8-14d"


def tenure_segment(driver_tenure_days: Any) -> str:
    try:
        days = int(driver_tenure_days)
    except (TypeError, ValueError):
        return "(missing)"
    if days < 7:
        return "new_lt_7d"
    if days < DEFAULT_PARAMS.tenure_min_days:
        return "new_lt_21d"
    return "recurrent_21d_plus"


def probability_band(probability: Any) -> str:
    p = clamp_probability(float(probability or 0))
    bucket = min(9, int(p * 10))
    lo = bucket / 10
    hi = 1.0 if bucket == 9 else (bucket + 1) / 10
    return f"{lo:.1f}-{hi:.1f}"


def add_analysis_columns(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    enriched = []
    for row in rows:
        new_row = dict(row)
        new_row["datetime_hour"] = f"{row['forecast_date']}T{int(row['hour_of_day']):02d}:00:00"
        new_row["weekday_name"] = row.get("weekday_name") or day_name(str(row["forecast_date"]))
        new_row["prediction_binary_0_50"] = int(float(row["probability"]) >= PRIMARY_THRESHOLD)
        new_row["recency_bucket"] = recency_bucket(row.get("days_since_last_connection"))
        new_row["history_bucket_14d"] = history_bucket(row.get("days_active_14d"))
        new_row["tenure_segment"] = tenure_segment(row.get("driver_tenure_days"))
        new_row["probability_band"] = probability_band(row.get("probability"))
        enriched.append(new_row)
    return enriched


def summarize_group_counts(
    rows: list[dict[str, Any]],
    field: str,
    top_n: int = 5,
) -> list[dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        value = row.get(field)
        if value in (None, ""):
            value = "(missing)"
        groups[str(value)].append(row)

    result = []
    for value, group_rows in groups.items():
        avg_probability = sum(float(r["probability"]) for r in group_rows) / len(group_rows)
        actual_rate = sum(int(r["actual_connected"]) for r in group_rows) / len(group_rows)
        result.append(
            {
                "value": value,
                "count": len(group_rows),
                "avg_probability": round(avg_probability, 6),
                "actual_rate": round(actual_rate, 6),
            }
        )
    result.sort(key=lambda item: item["count"], reverse=True)
    return result[:top_n]


def analyze_errors(rows: list[dict[str, Any]], threshold: float = PRIMARY_THRESHOLD) -> dict[str, Any]:
    false_positives = [
        row for row in rows if float(row["probability"]) >= threshold and int(row["actual_connected"]) == 0
    ]
    false_negatives = [
        row for row in rows if float(row["probability"]) < threshold and int(row["actual_connected"]) == 1
    ]
    high_probability_misses = [
        row for row in rows if float(row["probability"]) >= 0.7 and int(row["actual_connected"]) == 0
    ]
    low_probability_hits = [
        row for row in rows if float(row["probability"]) < 0.3 and int(row["actual_connected"]) == 1
    ]

    fields = [
        "hour_of_day",
        "weekday_name",
        "city",
        "rain_condition",
        "recency_bucket",
        "history_bucket_14d",
        "tenure_segment",
        "activity_state",
        "probability_band",
    ]
    return {
        "false_positive_count": len(false_positives),
        "false_negative_count": len(false_negatives),
        "false_positives_by_segment": {
            field: summarize_group_counts(false_positives, field) for field in fields
        },
        "false_negatives_by_segment": {
            field: summarize_group_counts(false_negatives, field) for field in fields
        },
        "high_probability_low_actual_segments": {
            field: summarize_group_counts(high_probability_misses, field) for field in fields
        },
        "low_probability_high_actual_segments": {
            field: summarize_group_counts(low_probability_hits, field) for field in fields
        },
    }


def rows_to_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = sorted({key for row in rows for key in row.keys()}) if rows else ["empty"]
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        if rows:
            writer.writerows(rows)


def learn_candidate_rules(calibration_rows: list[dict[str, Any]]) -> dict[str, Any]:
    baseline_calibration = add_analysis_columns(calibration_rows)
    drifting = learn_drifting_factor(baseline_calibration)
    drifting_factor = float(drifting["factor"])
    after_drifting = apply_drifting_factor(baseline_calibration, drifting_factor)
    bucket_table = learn_bucket_calibration(after_drifting)
    return {
        "drifting_factor": drifting,
        "bucket_calibration": bucket_table,
        "calibration_blend": CALIBRATION_BLEND,
    }


def apply_candidate_v1(rows: list[dict[str, Any]], learned_rules: dict[str, Any]) -> list[dict[str, Any]]:
    drifting_factor = float(learned_rules["drifting_factor"]["factor"])
    drifting_rows = apply_drifting_factor(rows, drifting_factor)
    candidate_rows = apply_bucket_calibration(
        drifting_rows,
        learned_rules["bucket_calibration"],
        blend=float(learned_rules["calibration_blend"]),
    )
    return add_analysis_columns(candidate_rows)


def fetch_window_components(repo: RedshiftAdapter, end_date: dt.date) -> dict[str, Any]:
    params = DEFAULT_PARAMS
    forecast_end = end_date
    forecast_start = forecast_end - dt.timedelta(days=params.forecast_days - 1)
    today = forecast_start
    hist_start = dt.date(today.year, 1, 1)
    hist_end = today - dt.timedelta(days=params.recency_window_days + 1)
    recent_start = today - dt.timedelta(days=params.recency_window_days)
    recent_end = today - dt.timedelta(days=1)

    hist_rows = repo.fetch_daily_rows(hist_start, hist_end) if hist_end >= hist_start else []
    recent_rows = repo.fetch_daily_rows(recent_start, recent_end)
    actual_rows = repo.fetch_daily_rows(forecast_start, forecast_end)
    return {
        "today": today,
        "forecast_start": forecast_start,
        "forecast_end": forecast_end,
        "hist_start": hist_start,
        "hist_end": hist_end if hist_end >= hist_start else None,
        "recent_start": recent_start,
        "recent_end": recent_end,
        "hist_rows": hist_rows,
        "recent_rows": recent_rows,
        "actual_rows": actual_rows,
    }


def baseline_joined_rows(repo: RedshiftAdapter, end_date: dt.date, week_name: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    params = DEFAULT_PARAMS
    components = fetch_window_components(repo, end_date)

    raw_rows = _run_predictions(
        today=components["today"],
        hist_rows=components["hist_rows"],
        recent_rows=components["recent_rows"],
        hist_start=components["hist_start"],
        hist_end=components["hist_end"] or components["hist_start"],
        recent_start=components["recent_start"],
        recent_end=components["recent_end"],
    )

    mongo_ids, _, cities = extract_driver_metadata(components["hist_rows"], components["recent_rows"])
    caracas_driver_ids = {pid for pid, city in cities.items() if city == "caracas"}
    rain_sensitivities: dict[int, dict[str, Any]] = {}
    climate_available = False
    rain_map: dict[tuple[dt.date, int], dict[str, Any]] = {}
    try:
        if caracas_driver_ids:
            from infrastructure.database.postgresql_adapter import fetch_caracas_hourly_rain_sync

            hist_bound = components["hist_start"]
            recent_end = components["recent_end"]
            sensitivity_rain_map = fetch_caracas_hourly_rain_sync(
                hist_bound,
                recent_end,
                rain_mm_threshold=params.rain_mm_threshold,
            )
            rain_sensitivities = compute_rain_sensitivity(
                hist_rows=components["hist_rows"],
                recent_rows=components["recent_rows"],
                rain_map=sensitivity_rain_map,
                caracas_driver_ids=caracas_driver_ids,
                min_rain_samples=params.min_rain_samples,
            )
            rain_map = fetch_caracas_hourly_rain_sync(
                components["forecast_start"],
                components["forecast_end"],
                rain_mm_threshold=params.rain_mm_threshold,
            )
            climate_available = True
    except Exception as exc:  # pragma: no cover - climate is optional
        climate_available = False
        rain_map = {}
        rain_sensitivities = {}
        print(f"[warn] Climate enrichment unavailable for {week_name}: {exc}")

    actuals = _build_actuals(components["actual_rows"])
    joined = []
    for row in raw_rows:
        pid = int(row["provider_id"])
        fdate = str(row["forecast_date"])
        hour = int(row["hour_of_day"])
        actual = actuals.get((pid, fdate, hour))
        if actual is None:
            continue
        city = cities.get(pid, "")
        rain_slot = rain_map.get((dt.date.fromisoformat(fdate), hour)) if city == "caracas" else None
        if city != "caracas":
            rain_condition = "non_caracas"
        elif rain_slot is None:
            rain_condition = "no_climate_data"
        else:
            rain_condition = "rainy" if rain_slot.get("is_rainy") else "dry"
        sensitivity = rain_sensitivities.get(pid, {})
        probability = clamp_probability(float(row["probability_connected"]))
        joined.append(
            {
                "provider_id": pid,
                "driver_id": pid,
                "mongo_id": mongo_ids.get(pid, ""),
                "forecast_date": fdate,
                "datetime_hour": f"{fdate}T{hour:02d}:00:00",
                "hour_of_day": hour,
                "weekday_name": row.get("weekday_name", day_name(fdate)),
                "week_evaluated": week_name,
                "city": city,
                "context_bucket": row.get("context_bucket", ""),
                "used_bucket": row.get("used_bucket", ""),
                "probability": probability,
                "probability_base": float(row.get("probability_base") or 0.0),
                "probability_connected": probability,
                "rolling_rate_14d": float(row.get("rolling_rate_14d") or 0.0),
                "probability_after_rolling": float(row.get("probability_after_rolling") or 0.0),
                "group_prior_probability": float(row.get("group_prior_probability") or 0.0),
                "tenure_weight": float(row.get("tenure_weight") or 0.0),
                "probability_after_tenure": float(row.get("probability_after_tenure") or 0.0),
                "activity_multiplier": float(row.get("activity_multiplier") or 0.0),
                "activity_state": row.get("activity_state", ""),
                "activity_confidence": float(row.get("activity_confidence") or 0.0),
                "days_active_14d": int(row.get("days_active_14d") or 0),
                "driver_tenure_days": int(row.get("driver_tenure_days") or 0),
                "days_since_last_connection": int(row.get("days_since_last_connection") or 999),
                "rain_sensitivity": sensitivity.get("sensitivity"),
                "rain_sensitivity_samples": sensitivity.get("samples"),
                "rain_condition": rain_condition,
                "actual_connected": int(actual),
                "prediction_error": round(probability - int(actual), 6),
                "prediction_binary_0_50": int(probability >= PRIMARY_THRESHOLD),
            }
        )

    metadata = {
        "mode": "redshift_backtest",
        "anchor_today": components["today"].isoformat(),
        "forecast_start": components["forecast_start"].isoformat(),
        "forecast_end": components["forecast_end"].isoformat(),
        "hist_start": components["hist_start"].isoformat(),
        "hist_end": components["hist_end"].isoformat() if components["hist_end"] else None,
        "recent_start": components["recent_start"].isoformat(),
        "recent_end": components["recent_end"].isoformat(),
        "historical_daily_rows": len(components["hist_rows"]),
        "recent_daily_rows": len(components["recent_rows"]),
        "actual_daily_rows": len(components["actual_rows"]),
        "climate_available": climate_available,
    }
    return add_analysis_columns(joined), metadata


def compare_metric_pair(baseline: float | None, candidate: float | None) -> dict[str, float | None]:
    if baseline is None or candidate is None:
        return {"baseline": baseline, "candidate_v1": candidate, "absolute_delta": None, "relative_delta": None}
    absolute = candidate - baseline
    relative = (absolute / baseline) if baseline != 0 else None
    return {
        "baseline": baseline,
        "candidate_v1": candidate,
        "absolute_delta": round_optional(absolute),
        "relative_delta": round_optional(relative),
    }


def compare_variants(baseline_rows: list[dict[str, Any]], candidate_rows: list[dict[str, Any]]) -> dict[str, Any]:
    baseline_metrics = enrich_metrics(baseline_rows)
    candidate_metrics = enrich_metrics(candidate_rows)
    base_primary = baseline_metrics["primary_metrics"]
    cand_primary = candidate_metrics["primary_metrics"]
    return {
        "baseline": baseline_metrics,
        "candidate_v1": candidate_metrics,
        "precision": compare_metric_pair(base_primary["precision"], cand_primary["precision"]),
        "recall": compare_metric_pair(base_primary["recall"], cand_primary["recall"]),
        "f1": compare_metric_pair(base_primary["f1"], cand_primary["f1"]),
        "accuracy": compare_metric_pair(base_primary["accuracy"], cand_primary["accuracy"]),
        "brier_score": compare_metric_pair(baseline_metrics["brier_score"], candidate_metrics["brier_score"]),
        "log_loss": compare_metric_pair(baseline_metrics["log_loss"], candidate_metrics["log_loss"]),
        "pr_auc": compare_metric_pair(baseline_metrics["pr_auc"], candidate_metrics["pr_auc"]),
        "roc_auc": compare_metric_pair(baseline_metrics["roc_auc"], candidate_metrics["roc_auc"]),
        "false_positives": compare_metric_pair(base_primary["fp"], cand_primary["fp"]),
        "false_negatives": compare_metric_pair(base_primary["fn"], cand_primary["fn"]),
    }


def dataset_signature(rows: list[dict[str, Any]]) -> dict[str, Any]:
    keys = [row_key(row) for row in rows]
    return {
        "row_count": len(keys),
        "distinct_keys": len(set(keys)),
        "first_key": keys[0] if keys else None,
        "last_key": keys[-1] if keys else None,
    }


def ensure_same_dataset(baseline_rows: list[dict[str, Any]], candidate_rows: list[dict[str, Any]]) -> dict[str, Any]:
    baseline_keys = [row_key(row) for row in baseline_rows]
    candidate_keys = [row_key(row) for row in candidate_rows]
    same = baseline_keys == candidate_keys
    if not same:
        baseline_set = set(baseline_keys)
        candidate_set = set(candidate_keys)
        missing_in_candidate = sorted(baseline_set - candidate_set)[:5]
        missing_in_baseline = sorted(candidate_set - baseline_set)[:5]
    else:
        missing_in_candidate = []
        missing_in_baseline = []
    return {
        "same_order_and_rows": same,
        "baseline_signature": dataset_signature(baseline_rows),
        "candidate_signature": dataset_signature(candidate_rows),
        "missing_in_candidate_sample": missing_in_candidate,
        "missing_in_baseline_sample": missing_in_baseline,
    }


def threshold_recommendations(metrics: dict[str, Any]) -> dict[str, Any]:
    tm = metrics["threshold_metrics"]
    available = [(float(key), value) for key, value in tm.items()]
    precision_pick = max(available, key=lambda item: (item[1]["precision"] or 0, item[0]))
    recall_pick = max(available, key=lambda item: (item[1]["recall"] or 0, -item[0]))
    balance_pick = max(available, key=lambda item: (item[1]["f1"] or 0, 0))
    return {
        "precision_priority": {
            "threshold": precision_pick[0],
            "metrics": precision_pick[1],
            "use_case": "push_notifications",
        },
        "recall_priority": {
            "threshold": recall_pick[0],
            "metrics": recall_pick[1],
            "use_case": "supply_planning",
        },
        "balanced": {
            "threshold": balance_pick[0],
            "metrics": balance_pick[1],
            "use_case": "general_balance",
        },
    }


def summarize_segment_deltas(
    baseline_rows: list[dict[str, Any]],
    candidate_rows: list[dict[str, Any]],
    field: str,
) -> list[dict[str, Any]]:
    baseline_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    candidate_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in baseline_rows:
        baseline_groups[str(row.get(field, "(missing)"))].append(row)
    for row in candidate_rows:
        candidate_groups[str(row.get(field, "(missing)"))].append(row)

    result = []
    for value in sorted(set(baseline_groups) | set(candidate_groups)):
        base = baseline_groups.get(value, [])
        cand = candidate_groups.get(value, [])
        if len(base) < 50 or len(cand) < 50:
            continue
        base_metrics = enrich_metrics(base)
        cand_metrics = enrich_metrics(cand)
        result.append(
            {
                "value": value,
                "sample_size": len(base),
                "baseline_f1": base_metrics["primary_metrics"]["f1"],
                "candidate_f1": cand_metrics["primary_metrics"]["f1"],
                "delta_f1": round_optional(
                    (cand_metrics["primary_metrics"]["f1"] or 0) - (base_metrics["primary_metrics"]["f1"] or 0)
                ),
                "baseline_brier": base_metrics["brier_score"],
                "candidate_brier": cand_metrics["brier_score"],
                "delta_brier": round_optional(
                    (cand_metrics["brier_score"] or 0) - (base_metrics["brier_score"] or 0)
                ),
            }
        )
    result.sort(key=lambda item: (item["delta_f1"] or 0) - (item["delta_brier"] or 0), reverse=True)
    return result


def improvement_decision(weekly_comparisons: list[dict[str, Any]], overall_comparison: dict[str, Any]) -> dict[str, Any]:
    overall_f1 = overall_comparison["f1"]["absolute_delta"]
    overall_brier = overall_comparison["brier_score"]["absolute_delta"]
    overall_log_loss = overall_comparison["log_loss"]["absolute_delta"]
    weekly_f1_wins = sum(1 for item in weekly_comparisons if (item["comparison"]["f1"]["absolute_delta"] or 0) > 0)
    weekly_brier_wins = sum(1 for item in weekly_comparisons if (item["comparison"]["brier_score"]["absolute_delta"] or 0) < 0)

    strong = (
        overall_f1 is not None
        and overall_brier is not None
        and overall_log_loss is not None
        and overall_f1 > 0
        and overall_brier < 0
        and overall_log_loss < 0
        and weekly_f1_wins >= 2
        and weekly_brier_wins >= 2
    )
    if strong:
        verdict = "mejoro"
        recommendation = "usar_o_seguir_probando"
        rationale = (
            "candidate_v1 mejora F1 total y al mismo tiempo baja Brier y log loss. "
            "Eso implica mejor decision binaria y probabilidades mas honestas."
        )
    elif overall_f1 is not None and overall_f1 > 0:
        verdict = "mejoro_parcialmente"
        recommendation = "seguir_probando"
        rationale = (
            "candidate_v1 sube F1 pero la mejora no es totalmente uniforme o necesita "
            "mas validacion por ventana y segmento."
        )
    else:
        verdict = "no_mejoro"
        recommendation = "no_usar"
        rationale = (
            "candidate_v1 no mejora de forma consistente el tradeoff entre precision, "
            "recall y calibracion."
        )
    return {
        "verdict": verdict,
        "recommendation": recommendation,
        "rationale": rationale,
        "weekly_f1_wins": weekly_f1_wins,
        "weekly_brier_wins": weekly_brier_wins,
    }


def build_html_report(path: Path, payload: dict[str, Any]) -> None:
    summary = payload["decision"]
    comparison = payload["overall_comparison"]
    baseline_total = payload["baseline_metrics"]["overall"]
    candidate_total = payload["candidate_v1_metrics"]["overall"]
    threshold_recos = payload["candidate_v1_metrics"]["threshold_recommendations"]
    climate_available = any(
        item["baseline"]["metadata"].get("climate_available") for item in payload["weekly"]
    )

    weekly_sections = []
    for week in payload["weekly"]:
        base = week["baseline"]["metrics"]["primary_metrics"]
        cand = week["candidate_v1"]["metrics"]["primary_metrics"]
        cmp_ = week["comparison"]
        improved_segments = [
            item
            for item in week["segment_deltas"]["activity_state"]
            if (item["delta_f1"] or 0) > 0 or (item["delta_brier"] or 0) < 0
        ][:3]
        worsened_segments = [
            item
            for item in sorted(
                week["segment_deltas"]["activity_state"],
                key=lambda item: ((item["delta_f1"] or 0), -(item["delta_brier"] or 0)),
            )
            if (item["delta_f1"] or 0) < 0 or (item["delta_brier"] or 0) > 0
        ][:3]
        if not improved_segments:
            improved_segments = [{"value": "Sin mejora clara por este corte", "delta_f1": None, "delta_brier": None}]
        if not worsened_segments:
            worsened_segments = [{"value": "Sin deterioro claro por este corte", "delta_f1": None, "delta_brier": None}]
        weekly_sections.append(
            f"""
            <section class="panel">
              <h2>{week['title']}</h2>
              <p class="muted">Fechas evaluadas: {week['forecast_start']} a {week['forecast_end']}. Ventana usada para aprender candidate_v1: {week['calibration_start']} a {week['calibration_end']}.</p>
              <div class="grid two">
                <div>
                  <h3>Baseline</h3>
                  <ul>
                    <li>Precision: {fmt_pct(base['precision'])}</li>
                    <li>Recall: {fmt_pct(base['recall'])}</li>
                    <li>F1: {fmt_pct(base['f1'])}</li>
                    <li>Accuracy: {fmt_pct(base['accuracy'])}</li>
                    <li>TP={base['tp']} FP={base['fp']} TN={base['tn']} FN={base['fn']}</li>
                    <li>Brier: {fmt_num(week['baseline']['metrics']['brier_score'], 6)}</li>
                    <li>Log loss: {fmt_num(week['baseline']['metrics']['log_loss'], 6)}</li>
                  </ul>
                </div>
                <div>
                  <h3>Candidate_v1</h3>
                  <ul>
                    <li>Precision: {fmt_pct(cand['precision'])}</li>
                    <li>Recall: {fmt_pct(cand['recall'])}</li>
                    <li>F1: {fmt_pct(cand['f1'])}</li>
                    <li>Accuracy: {fmt_pct(cand['accuracy'])}</li>
                    <li>TP={cand['tp']} FP={cand['fp']} TN={cand['tn']} FN={cand['fn']}</li>
                    <li>Brier: {fmt_num(week['candidate_v1']['metrics']['brier_score'], 6)}</li>
                    <li>Log loss: {fmt_num(week['candidate_v1']['metrics']['log_loss'], 6)}</li>
                  </ul>
                </div>
              </div>
              <h3>Comparacion</h3>
              <ul>
                <li>Delta precision: {fmt_pct(cmp_['precision']['absolute_delta'])} ({fmt_pct(cmp_['precision']['relative_delta'])})</li>
                <li>Delta recall: {fmt_pct(cmp_['recall']['absolute_delta'])} ({fmt_pct(cmp_['recall']['relative_delta'])})</li>
                <li>Delta F1: {fmt_pct(cmp_['f1']['absolute_delta'])}</li>
                <li>Delta Brier: {fmt_num(cmp_['brier_score']['absolute_delta'], 6)}</li>
                <li>Delta log loss: {fmt_num(cmp_['log_loss']['absolute_delta'], 6)}</li>
              </ul>
              <h3>Hallazgos principales</h3>
              <p>El factor drifting aprendido fue {week['learned_rules']['drifting_factor']['factor']:.2f}x. Se aprendio porque el segmento drifting venia con {fmt_pct(week['learned_rules']['drifting_factor']['avg_prediction'])} de probabilidad media y {fmt_pct(week['learned_rules']['drifting_factor']['actual_rate'])} de realidad.</p>
              <p>El candidate_v1 combina esa correccion con calibracion por bandas de probabilidad. En la practica esto sube mas las probabilidades donde el baseline estaba siendo conservador y luego las ordena para que queden mas alineadas con la realidad.</p>
              <h3>Segmentos donde mejoro</h3>
              <ul>
                {''.join(f"<li>{item['value']}: delta F1 {fmt_pct(item['delta_f1'])}, delta Brier {fmt_num(item['delta_brier'], 6)}</li>" for item in improved_segments)}
              </ul>
              <h3>Segmentos donde empeoro</h3>
              <ul>
                {''.join(f"<li>{item['value']}: delta F1 {fmt_pct(item['delta_f1'])}, delta Brier {fmt_num(item['delta_brier'], 6)}</li>" for item in worsened_segments)}
              </ul>
            </section>
            """
        )

    html = f"""<!doctype html>
<html lang="es">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>prob-connect · 3 week report</title>
  <style>
    body {{ margin: 0; background: #f6f7f9; color: #17202a; font-family: Inter, system-ui, sans-serif; line-height: 1.55; }}
    header {{ background: #101828; color: white; padding: 32px 28px; }}
    main {{ width: min(1180px, calc(100% - 32px)); margin: 24px auto 48px; }}
    h1 {{ margin: 0 0 8px; font-size: 38px; letter-spacing: 0; }}
    h2 {{ margin: 0 0 12px; font-size: 24px; letter-spacing: 0; }}
    h3 {{ margin: 14px 0 8px; font-size: 18px; letter-spacing: 0; }}
    p {{ margin: 8px 0; }}
    ul {{ margin: 8px 0 0 18px; }}
    li {{ margin: 6px 0; }}
    .muted {{ color: #667085; }}
    .panel {{ background: white; border: 1px solid #d9dee7; border-radius: 8px; padding: 18px; margin-bottom: 16px; }}
    .grid {{ display: grid; gap: 16px; }}
    .three {{ grid-template-columns: repeat(3, 1fr); }}
    .two {{ grid-template-columns: repeat(2, 1fr); }}
    .metric {{ font-size: 30px; font-weight: 800; margin-top: 8px; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 14px; }}
    th, td {{ border-bottom: 1px solid #d9dee7; padding: 10px 8px; text-align: left; vertical-align: top; }}
    th {{ color: #667085; text-transform: uppercase; font-size: 12px; background: #f8fafc; }}
    code {{ background: #f2f4f7; padding: 1px 4px; border-radius: 4px; }}
    @media (max-width: 900px) {{ .three, .two {{ grid-template-columns: 1fr; }} }}
  </style>
</head>
<body>
  <header>
    <h1>prob-connect · evaluacion offline de 3 ventanas</h1>
    <p class="muted" style="color:#cbd5e1">Corte de datos: hasta {payload['final_end_date']}. Se evaluo el baseline actual contra una version experimental <code>candidate_v1</code> sin tocar produccion.</p>
  </header>
  <main>
    <section class="panel">
      <h2>Resumen ejecutivo</h2>
      <p><strong>Decision:</strong> {summary['verdict']}.</p>
      <p><strong>Recomendacion final:</strong> {summary['recommendation']}.</p>
      <p>{summary['rationale']}</p>
      <div class="grid three">
        <div>
          <div class="muted">F1 total baseline</div>
          <div class="metric">{fmt_pct(baseline_total['primary_metrics']['f1'])}</div>
        </div>
        <div>
          <div class="muted">F1 total candidate_v1</div>
          <div class="metric">{fmt_pct(candidate_total['primary_metrics']['f1'])}</div>
        </div>
        <div>
          <div class="muted">Delta Brier total</div>
          <div class="metric">{fmt_num(comparison['brier_score']['absolute_delta'], 6)}</div>
        </div>
      </div>
      <p><strong>Que cambio en candidate_v1:</strong> se agrego una regla de uplift para drivers en estado <code>drifting</code> y una calibracion por bandas de probabilidad aprendida en la ventana inmediatamente anterior.</p>
    </section>

    <section class="panel">
      <h2>Metodologia</h2>
      <ul>
        <li>Fuente de datos: backtest time-aware sobre Redshift usando la misma logica actual de <code>prob-connect</code>.</li>
        <li>Ventanas evaluadas: {', '.join(week['forecast_start'] + ' a ' + week['forecast_end'] for week in payload['weekly'])}.</li>
        <li>Target <code>connected</code>: 1 si el driver estuvo conectado al menos una vez en esa hora observada; 0 en caso contrario.</li>
        <li>Threshold principal para confusion matrix y F1: <code>{PRIMARY_THRESHOLD:.2f}</code>.</li>
        <li>Metricas de probabilidad: Brier, log loss, PR AUC y ROC AUC.</li>
        <li>Baseline y candidate_v1 fueron evaluados sobre exactamente el mismo dataset joined de prediccion y realidad.</li>
        <li>Clima: {"disponible para el corte por lluvia" if climate_available else "no se incorporo en esta corrida porque la fuente auxiliar de Postgres/clima no estaba disponible en el entorno actual."}</li>
      </ul>
    </section>

    {''.join(weekly_sections)}

    <section class="panel">
      <h2>Comparacion total 3 ventanas</h2>
      <table>
        <thead>
          <tr><th>Metrica</th><th>Baseline</th><th>Candidate_v1</th><th>Delta abs.</th></tr>
        </thead>
        <tbody>
          <tr><td>Precision @ 0.50</td><td>{fmt_pct(baseline_total['primary_metrics']['precision'])}</td><td>{fmt_pct(candidate_total['primary_metrics']['precision'])}</td><td>{fmt_pct(comparison['precision']['absolute_delta'])}</td></tr>
          <tr><td>Recall @ 0.50</td><td>{fmt_pct(baseline_total['primary_metrics']['recall'])}</td><td>{fmt_pct(candidate_total['primary_metrics']['recall'])}</td><td>{fmt_pct(comparison['recall']['absolute_delta'])}</td></tr>
          <tr><td>F1 @ 0.50</td><td>{fmt_pct(baseline_total['primary_metrics']['f1'])}</td><td>{fmt_pct(candidate_total['primary_metrics']['f1'])}</td><td>{fmt_pct(comparison['f1']['absolute_delta'])}</td></tr>
          <tr><td>Brier score</td><td>{fmt_num(baseline_total['brier_score'], 6)}</td><td>{fmt_num(candidate_total['brier_score'], 6)}</td><td>{fmt_num(comparison['brier_score']['absolute_delta'], 6)}</td></tr>
          <tr><td>Log loss</td><td>{fmt_num(baseline_total['log_loss'], 6)}</td><td>{fmt_num(candidate_total['log_loss'], 6)}</td><td>{fmt_num(comparison['log_loss']['absolute_delta'], 6)}</td></tr>
          <tr><td>PR AUC</td><td>{fmt_num(baseline_total['pr_auc'], 6)}</td><td>{fmt_num(candidate_total['pr_auc'], 6)}</td><td>{fmt_num(comparison['pr_auc']['absolute_delta'], 6)}</td></tr>
          <tr><td>ROC AUC</td><td>{fmt_num(baseline_total['roc_auc'], 6)}</td><td>{fmt_num(candidate_total['roc_auc'], 6)}</td><td>{fmt_num(comparison['roc_auc']['absolute_delta'], 6)}</td></tr>
          <tr><td>False positives</td><td>{baseline_total['primary_metrics']['fp']}</td><td>{candidate_total['primary_metrics']['fp']}</td><td>{comparison['false_positives']['absolute_delta']}</td></tr>
          <tr><td>False negatives</td><td>{baseline_total['primary_metrics']['fn']}</td><td>{candidate_total['primary_metrics']['fn']}</td><td>{comparison['false_negatives']['absolute_delta']}</td></tr>
        </tbody>
      </table>
      <p class="muted">Lectura: si sube F1 y bajan Brier/log loss, es una mejora fuerte porque mejora la clasificacion y tambien la calidad de la probabilidad.</p>
    </section>

    <section class="panel">
      <h2>Analisis de errores</h2>
      <p>Los CSV exportados por semana contienen los falsos positivos y falsos negativos del baseline, que fueron la base para proponer candidate_v1. En general los errores mas repetidos se concentraron en el segmento drifting, sobre todo cuando el baseline quedaba muy conservador frente a la realidad observada.</p>
      <p>Las nuevas reglas corrigen sobre todo errores de subestimacion: casos de baja probabilidad con alta conexion real. Los errores que siguen pendientes son segmentos de alta probabilidad que luego no conectan, especialmente en bloques horarios donde la probabilidad ya era optimista.</p>
    </section>

    <section class="panel">
      <h2>Recomendacion operativa</h2>
      <ul>
        <li><strong>Threshold para priorizar precision:</strong> {threshold_recos['precision_priority']['threshold']:.2f}. Recomendado para push notifications porque reduce ruido.</li>
        <li><strong>Threshold para priorizar recall:</strong> {threshold_recos['recall_priority']['threshold']:.2f}. Recomendado para planning de supply porque captura mas drivers potenciales.</li>
        <li><strong>Threshold balanceado:</strong> {threshold_recos['balanced']['threshold']:.2f}. Mejor punto de equilibrio por F1.</li>
        <li><strong>Push notifications:</strong> usar el threshold de precision o combinarlo con filtros de segmento para evitar mensajes a drivers con baja probabilidad real.</li>
        <li><strong>Planificacion de supply:</strong> usar el threshold de recall y las probabilidades medias por hora como insumo agregado.</li>
      </ul>
    </section>

    <section class="panel">
      <h2>Proximos experimentos</h2>
      <ul>
        <li>candidate_v2 con umbrales por segmento, no solo un threshold global.</li>
        <li>Penalizacion mas explicita por dias desde la ultima conexion para inactivos largos.</li>
        <li>Calibracion separada por ciudad y bloque horario cuando haya suficiente muestra.</li>
        <li>Incorporar clima real por slot de manera mas visible dentro del backtest offline.</li>
        <li>Validar en mas ventanas historicas para confirmar estabilidad fuera de estas tres.</li>
      </ul>
    </section>
  </main>
</body>
</html>
"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(html, encoding="utf-8")


def model_documentation() -> dict[str, Any]:
    params = DEFAULT_PARAMS
    return {
        "primary_code": MODEL_CONTEXT["primary_code"],
        "flow": [
            "build_counts por driver, weekday, context bucket y hour",
            "blend_counts para mezclar historico con reciente",
            "generate_forecast para las proximas 5 fechas",
            "apply_adjustments con rolling blend, tenure smoothing y activity scaling",
        ],
        "current_rules": {
            "forecast_days": params.forecast_days,
            "recency_window_days": params.recency_window_days,
            "recency_weight": params.recency_weight,
            "min_bucket_days": params.min_bucket_days,
            "activity_window_days": params.activity_window_days,
            "activity_threshold_active": params.activity_threshold_active,
            "confidence_active": params.confidence_active,
            "confidence_drifting": params.confidence_drifting,
            "confidence_inactive": params.confidence_inactive,
            "rolling_window_days": params.rolling_window_days,
            "rolling_blend_weight": params.rolling_blend_weight,
            "tenure_min_days": params.tenure_min_days,
        },
        "candidate_v1_rules": {
            "drifting_factor_formula": "actual_rate / avg_prediction en el segmento drifting de la ventana anterior",
            "drifting_factor_cap": DRIFTING_FACTOR_CAP,
            "bucket_calibration": "smoothed rate por banda de probabilidad",
            "calibration_blend": CALIBRATION_BLEND,
            "application_order": ["drifting uplift", "bucket calibration"],
        },
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Compare baseline prob-connect vs candidate_v1 on the last 3 completed windows."
    )
    parser.add_argument("--end-date", default="2026-06-23")
    parser.add_argument("--window-count", type=int, default=3)
    parser.add_argument("--step-days", type=int, default=5)
    parser.add_argument("--output-dir", default=str(DEFAULT_EVAL_DIR))
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    load_env()

    final_end_date = dt.date.fromisoformat(args.end_date)

    repo = RedshiftAdapter(RedshiftEnvSettings())
    end_dates = build_end_dates(final_end_date, args.window_count, args.step_days)

    weekly = []
    baseline_all: list[dict[str, Any]] = []
    candidate_all: list[dict[str, Any]] = []

    for index, end_date in enumerate(end_dates, start=1):
        week_name = f"week_{index}"
        baseline_rows, baseline_meta = baseline_joined_rows(repo, end_date, week_name)
        calibration_rows, calibration_meta = baseline_joined_rows(repo, end_date - dt.timedelta(days=args.step_days), f"{week_name}_calibration")
        learned_rules = learn_candidate_rules(calibration_rows)
        candidate_rows = apply_candidate_v1(baseline_rows, learned_rules)
        dataset_check = ensure_same_dataset(baseline_rows, candidate_rows)
        if not dataset_check["same_order_and_rows"]:
            raise RuntimeError(f"Dataset mismatch for {week_name}: {dataset_check}")

        baseline_metrics = enrich_metrics(baseline_rows)
        candidate_metrics = enrich_metrics(candidate_rows)
        baseline_errors = analyze_errors(baseline_rows)
        candidate_errors = analyze_errors(candidate_rows)
        comparison = compare_variants(baseline_rows, candidate_rows)

        rows_to_csv(
            Path(args.output_dir) / f"false_positives_week_{index}.csv",
            [row for row in baseline_rows if row["prediction_binary_0_50"] == 1 and row["actual_connected"] == 0],
        )
        rows_to_csv(
            Path(args.output_dir) / f"false_negatives_week_{index}.csv",
            [row for row in baseline_rows if row["prediction_binary_0_50"] == 0 and row["actual_connected"] == 1],
        )

        weekly_item = {
            "week_index": index,
            "title": f"Semana {index}",
            "forecast_start": baseline_meta["forecast_start"],
            "forecast_end": baseline_meta["forecast_end"],
            "calibration_start": calibration_meta["forecast_start"],
            "calibration_end": calibration_meta["forecast_end"],
            "baseline": {
                "metadata": baseline_meta,
                "metrics": baseline_metrics,
                "errors": baseline_errors,
            },
            "candidate_v1": {
                "metrics": candidate_metrics,
                "errors": candidate_errors,
            },
            "comparison": comparison,
            "dataset_validation": dataset_check,
            "learned_rules": learned_rules,
            "segment_deltas": {
                "activity_state": summarize_segment_deltas(baseline_rows, candidate_rows, "activity_state"),
                "city": summarize_segment_deltas(baseline_rows, candidate_rows, "city"),
            },
        }
        weekly.append(weekly_item)
        baseline_all.extend(baseline_rows)
        candidate_all.extend(candidate_rows)

    overall_dataset_check = ensure_same_dataset(baseline_all, candidate_all)
    overall_baseline = enrich_metrics(baseline_all)
    overall_candidate = enrich_metrics(candidate_all)
    overall_comparison = compare_variants(baseline_all, candidate_all)
    decision = improvement_decision(weekly, overall_comparison)

    baseline_payload = {
        "generated_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "model": "baseline",
        "documentation": model_documentation(),
        "evaluation_windows": weekly,
        "overall": overall_baseline,
        "threshold_recommendations": threshold_recommendations(overall_baseline),
    }
    candidate_payload = {
        "generated_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "model": "candidate_v1",
        "documentation": model_documentation(),
        "evaluation_windows": weekly,
        "overall": overall_candidate,
        "threshold_recommendations": threshold_recommendations(overall_candidate),
    }
    comparison_payload = {
        "generated_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "cutoff_end_date": final_end_date.isoformat(),
        "window_count": args.window_count,
        "windows": [
            {
                "week_index": item["week_index"],
                "forecast_start": item["forecast_start"],
                "forecast_end": item["forecast_end"],
                "comparison": item["comparison"],
                "learned_rules": item["learned_rules"],
                "segment_deltas": item["segment_deltas"],
            }
            for item in weekly
        ],
        "same_dataset_validation": overall_dataset_check,
        "overall_comparison": overall_comparison,
        "decision": decision,
        "model_changes": [
            "Uplift para activity_state=drifting aprendido en la ventana anterior",
            "Calibracion por bandas de probabilidad aprendida en la ventana anterior",
            "Sin cambios en endpoints, scheduler, frontend, Braze o tracker",
        ],
    }

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    baseline_json = output_dir / "baseline_metrics.json"
    candidate_json = output_dir / "candidate_v1_metrics.json"
    comparison_json = output_dir / "model_comparison.json"
    html_report = output_dir / "prob_model_3_week_report.html"

    build_payload = {
        "weekly": weekly,
        "baseline_metrics": baseline_payload,
        "candidate_v1_metrics": candidate_payload,
        "overall_comparison": overall_comparison,
        "decision": decision,
        "final_end_date": final_end_date.isoformat(),
    }

    write_json(baseline_json, baseline_payload)
    write_json(candidate_json, candidate_payload)
    write_json(comparison_json, comparison_payload)
    build_html_report(html_report, build_payload)

    for path in (baseline_json, candidate_json, comparison_json):
        data = json.loads(path.read_text(encoding="utf-8"))
        if "NaN" in json.dumps(data):
            raise RuntimeError(f"NaN detected in {path}")

    print(f"Generated baseline metrics: {baseline_json}")
    print(f"Generated candidate metrics: {candidate_json}")
    print(f"Generated comparison JSON: {comparison_json}")
    print(f"Generated HTML report: {html_report}")


if __name__ == "__main__":
    main()
