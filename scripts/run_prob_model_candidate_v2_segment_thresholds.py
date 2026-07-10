#!/usr/bin/env python3
"""
Offline experiment: candidate_v2 with per-segment thresholds.

candidate_v2 reuses candidate_v1 probabilities and changes only the binary
decision rule: instead of a single global threshold, it learns thresholds by
activity_state on the immediately previous window.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import sys
from pathlib import Path
from typing import Any

from evaluate_probabilistic_model import DEFAULT_EVAL_DIR, clamp_probability, load_env, write_json

from run_prob_model_3_week_comparison import (
    PRIMARY_THRESHOLD,
    RedshiftAdapter,
    RedshiftEnvSettings,
    add_analysis_columns,
    apply_candidate_v1,
    baseline_joined_rows,
    build_end_dates,
    compare_metric_pair,
    dataset_signature,
    ensure_same_dataset,
    fmt_num,
    fmt_pct,
    learn_candidate_rules,
    model_documentation,
    roc_auc,
    safe_div,
    week_label,
)


THRESHOLD_GRID = [round(x, 2) for x in [0.2, 0.25, 0.3, 0.35, 0.4, 0.45, 0.5, 0.55, 0.6, 0.65, 0.7]]
SEGMENT_FIELD = "activity_state"


def round_optional(value: float | None, digits: int = 6) -> float | None:
    if value is None:
        return None
    return round(value, digits)


def threshold_metrics_segmented(
    rows: list[dict[str, Any]],
    threshold_map: dict[str, float],
    fallback_threshold: float,
) -> dict[str, Any]:
    tp = fp = tn = fn = 0
    for row in rows:
        segment = str(row.get(SEGMENT_FIELD) or "(missing)")
        threshold = float(threshold_map.get(segment, fallback_threshold))
        predicted = float(row["probability"]) >= threshold
        actual = int(row["actual_connected"]) == 1
        if predicted and actual:
            tp += 1
        elif predicted and not actual:
            fp += 1
        elif not predicted and actual:
            fn += 1
        else:
            tn += 1

    precision = safe_div(tp, tp + fp)
    recall = safe_div(tp, tp + fn)
    f1 = None if precision is None or recall is None or precision + recall == 0 else 2 * precision * recall / (precision + recall)
    return {
        "threshold_map": threshold_map,
        "fallback_threshold": fallback_threshold,
        "tp": tp,
        "fp": fp,
        "tn": tn,
        "fn": fn,
        "predicted_positive": tp + fp,
        "predicted_negative": tn + fn,
        "precision": round_optional(precision),
        "recall": round_optional(recall),
        "f1": round_optional(f1),
        "accuracy": round_optional(safe_div(tp + tn, len(rows))),
        "false_positive_rate": round_optional(safe_div(fp, fp + tn)),
        "false_negative_rate": round_optional(safe_div(fn, fn + tp)),
    }


def compute_probability_metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    positives = sum(int(row["actual_connected"]) for row in rows)
    n = len(rows)
    if n == 0:
        return {
            "row_count": 0,
            "positive_count": 0,
            "negative_count": 0,
            "base_rate": None,
            "avg_probability": None,
            "brier_score": None,
            "log_loss": None,
            "pr_auc": None,
            "roc_auc": None,
            "distinct_drivers": 0,
        }

    brier = sum((float(row["probability"]) - int(row["actual_connected"])) ** 2 for row in rows) / n
    eps = 1e-15
    log_loss = -sum(
        int(row["actual_connected"]) * math.log(min(1 - eps, max(eps, float(row["probability"]))))
        + (1 - int(row["actual_connected"])) * math.log(1 - min(1 - eps, max(eps, float(row["probability"]))))
        for row in rows
    ) / n

    ranked = sorted(rows, key=lambda row: float(row["probability"]), reverse=True)
    tp = 0
    precision_sum = 0.0
    for idx, row in enumerate(ranked, start=1):
        if int(row["actual_connected"]) == 1:
            tp += 1
            precision_sum += tp / idx
    pr_auc = precision_sum / positives if positives and positives < n else None

    return {
        "row_count": n,
        "positive_count": positives,
        "negative_count": n - positives,
        "base_rate": round_optional(positives / n),
        "avg_probability": round_optional(sum(float(row["probability"]) for row in rows) / n),
        "brier_score": round_optional(brier),
        "log_loss": round_optional(log_loss),
        "pr_auc": round_optional(pr_auc),
        "roc_auc": roc_auc(rows),
        "distinct_drivers": len({int(row["provider_id"]) for row in rows}),
    }


def score_threshold(rows: list[dict[str, Any]], threshold: float) -> dict[str, Any]:
    return threshold_metrics_segmented(rows, {}, threshold)


def learn_segment_thresholds(
    calibration_rows: list[dict[str, Any]],
    threshold_grid: list[float] | None = None,
    min_segment_rows: int = 100,
) -> dict[str, Any]:
    threshold_grid = threshold_grid or THRESHOLD_GRID
    global_candidates = []
    for threshold in threshold_grid:
        metrics = score_threshold(calibration_rows, threshold)
        global_candidates.append((threshold, metrics["f1"] or 0.0, metrics))
    global_best_threshold, _, global_best_metrics = max(global_candidates, key=lambda item: (item[1], -(abs(item[0] - PRIMARY_THRESHOLD))))

    by_segment: dict[str, list[dict[str, Any]]] = {}
    for row in calibration_rows:
        by_segment.setdefault(str(row.get(SEGMENT_FIELD) or "(missing)"), []).append(row)

    segment_thresholds: dict[str, float] = {}
    segment_details: dict[str, Any] = {}
    for segment, rows in by_segment.items():
        if len(rows) < min_segment_rows:
            segment_thresholds[segment] = global_best_threshold
            segment_details[segment] = {
                "sample_size": len(rows),
                "chosen_threshold": global_best_threshold,
                "fallback_used": True,
            }
            continue
        candidates = []
        for threshold in threshold_grid:
            metrics = score_threshold(rows, threshold)
            candidates.append((threshold, metrics["f1"] or 0.0, metrics))
        chosen_threshold, _, chosen_metrics = max(candidates, key=lambda item: (item[1], -(abs(item[0] - PRIMARY_THRESHOLD))))
        segment_thresholds[segment] = chosen_threshold
        segment_details[segment] = {
            "sample_size": len(rows),
            "chosen_threshold": chosen_threshold,
            "fallback_used": False,
            "precision": chosen_metrics["precision"],
            "recall": chosen_metrics["recall"],
            "f1": chosen_metrics["f1"],
        }

    return {
        "segment_field": SEGMENT_FIELD,
        "global_best_threshold": global_best_threshold,
        "global_best_metrics": global_best_metrics,
        "segment_thresholds": segment_thresholds,
        "segment_details": segment_details,
        "threshold_grid": threshold_grid,
    }


def apply_segment_thresholds(
    rows: list[dict[str, Any]],
    threshold_learning: dict[str, Any],
) -> list[dict[str, Any]]:
    segment_thresholds = threshold_learning["segment_thresholds"]
    fallback = float(threshold_learning["global_best_threshold"])
    out = []
    for row in rows:
        new_row = dict(row)
        threshold = float(segment_thresholds.get(str(row.get(SEGMENT_FIELD) or "(missing)"), fallback))
        new_row["segment_threshold"] = threshold
        new_row["prediction_binary_segmented"] = int(float(row["probability"]) >= threshold)
        out.append(new_row)
    return out


def candidate_v2_metrics(
    rows: list[dict[str, Any]],
    threshold_learning: dict[str, Any],
) -> dict[str, Any]:
    rows = apply_segment_thresholds(rows, threshold_learning)
    prob = compute_probability_metrics(rows)
    segmented = threshold_metrics_segmented(
        rows,
        threshold_learning["segment_thresholds"],
        float(threshold_learning["global_best_threshold"]),
    )
    prob["primary_metrics"] = segmented
    prob["predicted_connection_rate_segmented"] = round_optional(
        safe_div(segmented["predicted_positive"], len(rows))
    )
    prob["threshold_learning"] = threshold_learning
    return prob


def compare_baseline_to_candidate_v2(
    baseline_metrics: dict[str, Any],
    candidate_v2_metrics_payload: dict[str, Any],
) -> dict[str, Any]:
    base_primary = baseline_metrics["primary_metrics"]
    cand_primary = candidate_v2_metrics_payload["primary_metrics"]
    return {
        "precision": compare_metric_pair(base_primary["precision"], cand_primary["precision"]),
        "recall": compare_metric_pair(base_primary["recall"], cand_primary["recall"]),
        "f1": compare_metric_pair(base_primary["f1"], cand_primary["f1"]),
        "accuracy": compare_metric_pair(base_primary["accuracy"], cand_primary["accuracy"]),
        "brier_score": compare_metric_pair(baseline_metrics["brier_score"], candidate_v2_metrics_payload["brier_score"]),
        "log_loss": compare_metric_pair(baseline_metrics["log_loss"], candidate_v2_metrics_payload["log_loss"]),
        "pr_auc": compare_metric_pair(baseline_metrics["pr_auc"], candidate_v2_metrics_payload["pr_auc"]),
        "roc_auc": compare_metric_pair(baseline_metrics["roc_auc"], candidate_v2_metrics_payload["roc_auc"]),
        "false_positives": compare_metric_pair(base_primary["fp"], cand_primary["fp"]),
        "false_negatives": compare_metric_pair(base_primary["fn"], cand_primary["fn"]),
    }


def build_html_report(path: Path, payload: dict[str, Any]) -> None:
    overall = payload["overall_comparison"]
    baseline_total = payload["baseline_metrics"]["overall"]
    candidate_v1_total = payload["candidate_v1_metrics"]["overall"]
    candidate_v2_total = payload["candidate_v2_metrics"]["overall"]

    weekly_cards = []
    for week in payload["weekly"]:
        learning = week["candidate_v2"]["metrics"]["threshold_learning"]
        segmented = learning["segment_thresholds"]
        weekly_cards.append(
            f"""
            <section class="panel">
              <h2>Semana {week['week_index']}</h2>
              <p class="muted">Evaluada: {week['forecast_start']} a {week['forecast_end']}. Aprendizaje de thresholds: {week['calibration_start']} a {week['calibration_end']}.</p>
              <p><strong>Thresholds aprendidos por segmento:</strong> active={segmented.get('active', learning['global_best_threshold']):.2f}, drifting={segmented.get('drifting', learning['global_best_threshold']):.2f}, inactive={segmented.get('inactive', learning['global_best_threshold']):.2f}, fallback={learning['global_best_threshold']:.2f}.</p>
              <ul>
                <li>Baseline F1: {fmt_pct(week['baseline']['metrics']['primary_metrics']['f1'])}</li>
                <li>Candidate_v1 F1: {fmt_pct(week['candidate_v1']['metrics']['primary_metrics']['f1'])}</li>
                <li>Candidate_v2 F1: {fmt_pct(week['candidate_v2']['metrics']['primary_metrics']['f1'])}</li>
                <li>Candidate_v2 precision: {fmt_pct(week['candidate_v2']['metrics']['primary_metrics']['precision'])}</li>
                <li>Candidate_v2 recall: {fmt_pct(week['candidate_v2']['metrics']['primary_metrics']['recall'])}</li>
              </ul>
            </section>
            """
        )

    html = f"""<!doctype html>
<html lang="es">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>candidate_v2 · thresholds por segmento</title>
  <style>
    body {{ margin: 0; background: #f6f7f9; color: #17202a; font-family: Inter, system-ui, sans-serif; line-height: 1.55; }}
    header {{ background: #101828; color: white; padding: 32px 28px; }}
    main {{ width: min(1120px, calc(100% - 32px)); margin: 24px auto 48px; }}
    .panel {{ background: white; border: 1px solid #d9dee7; border-radius: 8px; padding: 18px; margin-bottom: 16px; }}
    h1, h2 {{ letter-spacing: 0; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 14px; }}
    th, td {{ border-bottom: 1px solid #d9dee7; padding: 10px 8px; text-align: left; vertical-align: top; }}
    th {{ color: #667085; text-transform: uppercase; font-size: 12px; background: #f8fafc; }}
    .muted {{ color: #667085; }}
  </style>
</head>
<body>
  <header>
    <h1>candidate_v2 con thresholds por segmento</h1>
    <p class="muted" style="color:#cbd5e1">Corte de datos: hasta {payload['final_end_date']}. Mismas probabilidades de candidate_v1, pero con thresholds por <code>activity_state</code> aprendidos en la ventana anterior.</p>
  </header>
  <main>
    <section class="panel">
      <h2>Resumen</h2>
      <p><strong>Idea:</strong> no todos los segmentos toleran el mismo threshold. En particular, si <code>drifting</code> sigue subestimado incluso despues de candidate_v1, un threshold mas bajo puede capturar mas verdaderos positivos sin tocar el score.</p>
      <table>
        <thead>
          <tr><th>Metrica</th><th>Baseline</th><th>Candidate_v1</th><th>Candidate_v2</th></tr>
        </thead>
        <tbody>
          <tr><td>Precision @ decision rule</td><td>{fmt_pct(baseline_total['primary_metrics']['precision'])}</td><td>{fmt_pct(candidate_v1_total['primary_metrics']['precision'])}</td><td>{fmt_pct(candidate_v2_total['primary_metrics']['precision'])}</td></tr>
          <tr><td>Recall @ decision rule</td><td>{fmt_pct(baseline_total['primary_metrics']['recall'])}</td><td>{fmt_pct(candidate_v1_total['primary_metrics']['recall'])}</td><td>{fmt_pct(candidate_v2_total['primary_metrics']['recall'])}</td></tr>
          <tr><td>F1 @ decision rule</td><td>{fmt_pct(baseline_total['primary_metrics']['f1'])}</td><td>{fmt_pct(candidate_v1_total['primary_metrics']['f1'])}</td><td>{fmt_pct(candidate_v2_total['primary_metrics']['f1'])}</td></tr>
          <tr><td>Brier</td><td>{fmt_num(baseline_total['brier_score'], 6)}</td><td>{fmt_num(candidate_v1_total['brier_score'], 6)}</td><td>{fmt_num(candidate_v2_total['brier_score'], 6)}</td></tr>
          <tr><td>Log loss</td><td>{fmt_num(baseline_total['log_loss'], 6)}</td><td>{fmt_num(candidate_v1_total['log_loss'], 6)}</td><td>{fmt_num(candidate_v2_total['log_loss'], 6)}</td></tr>
        </tbody>
      </table>
      <p><strong>Lectura:</strong> candidate_v2 solo cambia la regla de decision. Por eso Brier y log loss son iguales a candidate_v1; lo que puede mejorar aqui es precision/recall/F1.</p>
    </section>

    <section class="panel">
      <h2>Comparacion baseline vs candidate_v2</h2>
      <ul>
        <li>Delta precision: {fmt_pct(overall['precision']['absolute_delta'])}</li>
        <li>Delta recall: {fmt_pct(overall['recall']['absolute_delta'])}</li>
        <li>Delta F1: {fmt_pct(overall['f1']['absolute_delta'])}</li>
        <li>Delta false positives: {overall['false_positives']['absolute_delta']}</li>
        <li>Delta false negatives: {overall['false_negatives']['absolute_delta']}</li>
      </ul>
    </section>

    {''.join(weekly_cards)}
  </main>
</body>
</html>
"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(html, encoding="utf-8")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run candidate_v2 segmented threshold experiment.")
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
    candidate_v1_all: list[dict[str, Any]] = []
    candidate_v2_all: list[dict[str, Any]] = []

    for index, end_date in enumerate(end_dates, start=1):
        week_name = f"week_{index}"
        baseline_rows, baseline_meta = baseline_joined_rows(repo, end_date, week_name)
        calibration_rows, calibration_meta = baseline_joined_rows(repo, end_date - dt.timedelta(days=args.step_days), f"{week_name}_calibration")
        learned_rules = learn_candidate_rules(calibration_rows)
        candidate_v1_rows = apply_candidate_v1(baseline_rows, learned_rules)
        calibration_candidate_v1_rows = apply_candidate_v1(calibration_rows, learned_rules)
        threshold_learning = learn_segment_thresholds(calibration_candidate_v1_rows)
        candidate_v2_rows = apply_segment_thresholds(candidate_v1_rows, threshold_learning)

        for rows in (baseline_rows, candidate_v1_rows, candidate_v2_rows):
            for row in rows:
                row["week_evaluated"] = week_name

        baseline_metrics = compute_probability_metrics(baseline_rows)
        baseline_metrics["primary_metrics"] = score_threshold(baseline_rows, PRIMARY_THRESHOLD)
        candidate_v1_metrics_payload = compute_probability_metrics(candidate_v1_rows)
        candidate_v1_metrics_payload["primary_metrics"] = score_threshold(candidate_v1_rows, PRIMARY_THRESHOLD)
        candidate_v2_metrics_payload = candidate_v2_metrics(candidate_v1_rows, threshold_learning)

        weekly.append(
            {
                "week_index": index,
                "forecast_start": baseline_meta["forecast_start"],
                "forecast_end": baseline_meta["forecast_end"],
                "calibration_start": calibration_meta["forecast_start"],
                "calibration_end": calibration_meta["forecast_end"],
                "baseline": {"metrics": baseline_metrics},
                "candidate_v1": {"metrics": candidate_v1_metrics_payload},
                "candidate_v2": {"metrics": candidate_v2_metrics_payload},
                "dataset_validation": ensure_same_dataset(baseline_rows, candidate_v2_rows),
            }
        )
        baseline_all.extend(baseline_rows)
        candidate_v1_all.extend(candidate_v1_rows)
        candidate_v2_all.extend(candidate_v2_rows)

    overall_baseline = compute_probability_metrics(baseline_all)
    overall_baseline["primary_metrics"] = score_threshold(baseline_all, PRIMARY_THRESHOLD)
    overall_candidate_v1 = compute_probability_metrics(candidate_v1_all)
    overall_candidate_v1["primary_metrics"] = score_threshold(candidate_v1_all, PRIMARY_THRESHOLD)

    # learn a synthetic overall threshold map from all calibration windows would leak across windows;
    # so overall candidate_v2 is the concatenation of per-week decisions already learned time-aware.
    overall_candidate_v2 = compute_probability_metrics(candidate_v2_all)
    # use row-level segmented predictions to compute the overall confusion matrix
    tp = fp = tn = fn = 0
    for row in candidate_v2_all:
        predicted = int(row["prediction_binary_segmented"]) == 1
        actual = int(row["actual_connected"]) == 1
        if predicted and actual:
            tp += 1
        elif predicted and not actual:
            fp += 1
        elif not predicted and actual:
            fn += 1
        else:
            tn += 1
    precision = safe_div(tp, tp + fp)
    recall = safe_div(tp, tp + fn)
    f1 = None if precision is None or recall is None or precision + recall == 0 else 2 * precision * recall / (precision + recall)
    overall_candidate_v2["primary_metrics"] = {
        "tp": tp,
        "fp": fp,
        "tn": tn,
        "fn": fn,
        "predicted_positive": tp + fp,
        "predicted_negative": tn + fn,
        "precision": round_optional(precision),
        "recall": round_optional(recall),
        "f1": round_optional(f1),
        "accuracy": round_optional(safe_div(tp + tn, len(candidate_v2_all))),
    }

    overall_comparison = compare_baseline_to_candidate_v2(overall_baseline, overall_candidate_v2)

    output_dir = Path(args.output_dir)
    candidate_v2_json = output_dir / "candidate_v2_metrics.json"
    comparison_json = output_dir / "candidate_v2_comparison.json"
    html_report = output_dir / "prob_model_3_week_report_candidate_v2.html"

    baseline_payload = {
        "model": "baseline",
        "overall": overall_baseline,
        "evaluation_windows": weekly,
        "documentation": model_documentation(),
    }
    candidate_v1_payload = {
        "model": "candidate_v1",
        "overall": overall_candidate_v1,
        "evaluation_windows": weekly,
        "documentation": model_documentation(),
    }
    candidate_v2_payload = {
        "generated_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "model": "candidate_v2_segment_thresholds",
        "segment_field": SEGMENT_FIELD,
        "threshold_grid": THRESHOLD_GRID,
        "overall": overall_candidate_v2,
        "evaluation_windows": weekly,
        "documentation": model_documentation(),
    }
    comparison_payload = {
        "generated_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "same_dataset_validation": ensure_same_dataset(baseline_all, candidate_v2_all),
        "overall_comparison": overall_comparison,
        "weekly": weekly,
    }

    write_json(candidate_v2_json, candidate_v2_payload)
    write_json(comparison_json, comparison_payload)
    build_html_report(
        html_report,
        {
            "weekly": weekly,
            "baseline_metrics": baseline_payload,
            "candidate_v1_metrics": candidate_v1_payload,
            "candidate_v2_metrics": candidate_v2_payload,
            "overall_comparison": overall_comparison,
            "final_end_date": final_end_date.isoformat(),
        },
    )

    print(f"Generated candidate_v2 metrics: {candidate_v2_json}")
    print(f"Generated candidate_v2 comparison: {comparison_json}")
    print(f"Generated candidate_v2 HTML report: {html_report}")


if __name__ == "__main__":
    main()
