#!/usr/bin/env python3
"""
Run offline probability-adjustment experiments for prob-connect.

The experiment is intentionally time-aware:
- Learn calibration parameters on the forecast window immediately before the
  evaluation window.
- Apply those parameters to the target evaluation window.
- Compare baseline vs adjusted probabilities without touching production.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
from collections import defaultdict
from pathlib import Path
from typing import Any, Callable

from evaluate_probabilistic_model import (
    DEFAULT_EVAL_DIR,
    DEFAULT_THRESHOLDS,
    calibration_by_bucket,
    clamp_probability,
    compute_metrics,
    fetch_redshift_backtest_rows,
    load_env,
    segment_summary,
    write_json,
)


PRIMARY_THRESHOLD = 0.5
CALIBRATION_BLEND = 0.75
DRIFTING_FACTOR_CAP = 2.5


def bucket_id(probability: float) -> int:
    return min(9, int(clamp_probability(probability) * 10))


def probability_bucket_label(bucket: int) -> str:
    lo = bucket / 10
    hi = 1.0 if bucket == 9 else (bucket + 1) / 10
    return f"{lo:.1f}-{hi:.1f}"


def clone_rows_with_probability(
    rows: list[dict[str, Any]],
    transform: Callable[[dict[str, Any]], float],
) -> list[dict[str, Any]]:
    result = []
    for row in rows:
        new_row = dict(row)
        probability = clamp_probability(transform(row))
        new_row["probability"] = probability
        new_row["probability_connected"] = probability
        new_row["prediction_error"] = round(
            probability - int(new_row["actual_connected"]),
            6,
        )
        result.append(new_row)
    return result


def learn_bucket_calibration(
    rows: list[dict[str, Any]],
    prior_weight: float = 50.0,
) -> dict[int, dict[str, float | int | str]]:
    global_actual = (
        sum(int(row["actual_connected"]) for row in rows) / len(rows)
        if rows else 0.0
    )
    groups: dict[int, dict[str, float]] = defaultdict(
        lambda: {"n": 0, "sum_pred": 0.0, "sum_actual": 0.0}
    )
    for row in rows:
        bucket = bucket_id(float(row["probability"]))
        groups[bucket]["n"] += 1
        groups[bucket]["sum_pred"] += float(row["probability"])
        groups[bucket]["sum_actual"] += int(row["actual_connected"])

    table: dict[int, dict[str, float | int | str]] = {}
    for bucket in range(10):
        group = groups[bucket]
        n = int(group["n"])
        if n:
            avg_pred = group["sum_pred"] / n
            observed = group["sum_actual"] / n
            smoothed = (group["sum_actual"] + prior_weight * global_actual) / (
                n + prior_weight
            )
        else:
            avg_pred = (bucket + 0.5) / 10
            observed = global_actual
            smoothed = global_actual
        table[bucket] = {
            "bucket": probability_bucket_label(bucket),
            "sample_size": n,
            "avg_prediction": round(avg_pred, 6),
            "observed_rate": round(observed, 6),
            "calibrated_rate": round(smoothed, 6),
        }
    return table


def apply_bucket_calibration(
    rows: list[dict[str, Any]],
    calibration_table: dict[int, dict[str, float | int | str]],
    blend: float = CALIBRATION_BLEND,
) -> list[dict[str, Any]]:
    def transform(row: dict[str, Any]) -> float:
        probability = float(row["probability"])
        bucket = bucket_id(probability)
        calibrated = float(calibration_table[bucket]["calibrated_rate"])
        return blend * calibrated + (1 - blend) * probability

    return clone_rows_with_probability(rows, transform)


def learn_drifting_factor(rows: list[dict[str, Any]]) -> dict[str, float | int]:
    drifting = [row for row in rows if row.get("activity_state") == "drifting"]
    if not drifting:
        return {
            "sample_size": 0,
            "avg_prediction": 0.0,
            "actual_rate": 0.0,
            "factor": 1.0,
        }
    avg_prediction = sum(float(row["probability"]) for row in drifting) / len(drifting)
    actual_rate = sum(int(row["actual_connected"]) for row in drifting) / len(drifting)
    raw_factor = actual_rate / avg_prediction if avg_prediction > 0 else 1.0
    factor = min(DRIFTING_FACTOR_CAP, max(0.5, raw_factor))
    return {
        "sample_size": len(drifting),
        "avg_prediction": round(avg_prediction, 6),
        "actual_rate": round(actual_rate, 6),
        "raw_factor": round(raw_factor, 6),
        "factor": round(factor, 6),
    }


def apply_drifting_factor(
    rows: list[dict[str, Any]],
    factor: float,
) -> list[dict[str, Any]]:
    def transform(row: dict[str, Any]) -> float:
        probability = float(row["probability"])
        if row.get("activity_state") == "drifting":
            return min(0.98, probability * factor)
        return probability

    return clone_rows_with_probability(rows, transform)


def variant_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    metrics = compute_metrics(rows, list(DEFAULT_THRESHOLDS), PRIMARY_THRESHOLD)
    return {
        "scores": {
            "brier_score": metrics["brier_score"],
            "log_loss": metrics["log_loss"],
            "pr_auc": metrics["pr_auc"],
            "base_rate": metrics["base_rate"],
            "avg_probability": metrics["avg_probability"],
        },
        "threshold_metrics": metrics["threshold_metrics"],
        "primary_metrics": metrics["primary_metrics"],
        "calibration_by_probability_bucket": calibration_by_bucket(rows),
        "segments": {
            "activity_state": segment_summary(
                rows,
                field="activity_state",
                threshold=PRIMARY_THRESHOLD,
                min_rows=max(20, int(len(rows) * 0.005)),
            )
        },
    }


def deltas(
    baseline: dict[str, Any],
    variant: dict[str, Any],
) -> dict[str, float | None]:
    base_scores = baseline["scores"]
    var_scores = variant["scores"]
    base_primary = baseline["primary_metrics"]
    var_primary = variant["primary_metrics"]
    return {
        "brier_score": round(var_scores["brier_score"] - base_scores["brier_score"], 6),
        "log_loss": round(var_scores["log_loss"] - base_scores["log_loss"], 6),
        "pr_auc": round(var_scores["pr_auc"] - base_scores["pr_auc"], 6),
        "precision_at_0_50": round(
            var_primary["precision"] - base_primary["precision"],
            6,
        ),
        "recall_at_0_50": round(var_primary["recall"] - base_primary["recall"], 6),
        "f1_at_0_50": round(var_primary["f1"] - base_primary["f1"], 6),
    }


def fmt_pct(value: float | None) -> str:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return "n/a"
    return f"{value * 100:.1f}%"


def fmt_delta(value: float | None, invert: bool = False) -> str:
    if value is None:
        return "n/a"
    display = -value if invert else value
    sign = "+" if display > 0 else ""
    return f"{sign}{display:.4f}"


def write_html_report(path: Path, payload: dict[str, Any]) -> None:
    variants = payload["variants"]
    order = ["baseline", "bucket_calibration", "drifting_factor", "combined"]
    names = {
        "baseline": "Baseline",
        "bucket_calibration": "Calibracion por bucket",
        "drifting_factor": "Ajuste drifting",
        "combined": "Combinado",
    }

    rows_html = []
    for key in order:
        variant = variants[key]
        primary = variant["primary_metrics"]
        scores = variant["scores"]
        delta = variant.get("delta_vs_baseline", {})
        rows_html.append(
            f"""
            <tr>
              <td>{names[key]}</td>
              <td>{scores['brier_score']:.6f}<br><small>{fmt_delta(delta.get('brier_score'), invert=True)}</small></td>
              <td>{scores['log_loss']:.6f}<br><small>{fmt_delta(delta.get('log_loss'), invert=True)}</small></td>
              <td>{scores['pr_auc']:.6f}<br><small>{fmt_delta(delta.get('pr_auc'))}</small></td>
              <td>{fmt_pct(primary['precision'])}<br><small>{fmt_delta(delta.get('precision_at_0_50'))}</small></td>
              <td>{fmt_pct(primary['recall'])}<br><small>{fmt_delta(delta.get('recall_at_0_50'))}</small></td>
              <td>{fmt_pct(primary['f1'])}<br><small>{fmt_delta(delta.get('f1_at_0_50'))}</small></td>
            </tr>
            """
        )

    drift = payload["learned_parameters"]["drifting_factor"]
    bucket_rows = []
    for bucket in payload["learned_parameters"]["bucket_calibration"].values():
        bucket_rows.append(
            f"""
            <tr>
              <td>{bucket['bucket']}</td>
              <td>{bucket['sample_size']:,}</td>
              <td>{fmt_pct(bucket['avg_prediction'])}</td>
              <td>{fmt_pct(bucket['observed_rate'])}</td>
              <td>{fmt_pct(bucket['calibrated_rate'])}</td>
            </tr>
            """
        )

    html = f"""<!doctype html>
<html lang="es">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Experimento de mejora del modelo probabilistico</title>
  <style>
    body {{ margin: 0; background: #f6f7f9; color: #17202a; font-family: Inter, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; line-height: 1.5; }}
    header {{ background: #111827; color: white; padding: 34px 28px; }}
    main {{ width: min(1120px, calc(100% - 32px)); margin: 24px auto 52px; }}
    h1 {{ margin: 0 0 10px; font-size: clamp(30px, 4vw, 46px); letter-spacing: 0; line-height: 1.05; }}
    h2 {{ margin: 0 0 14px; font-size: 23px; letter-spacing: 0; }}
    p {{ margin-top: 0; }}
    .muted {{ color: #667085; }}
    .grid {{ display: grid; grid-template-columns: repeat(12, 1fr); gap: 16px; margin-bottom: 16px; }}
    .panel {{ background: white; border: 1px solid #d9dee7; border-radius: 8px; padding: 18px; box-shadow: 0 1px 2px rgba(16,24,40,.04); }}
    .span-4 {{ grid-column: span 4; }} .span-6 {{ grid-column: span 6; }} .span-12 {{ grid-column: span 12; }}
    .metric .label {{ color: #667085; font-size: 13px; font-weight: 700; text-transform: uppercase; letter-spacing: .04em; }}
    .metric .value {{ margin-top: 8px; font-size: 32px; font-weight: 800; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 14px; }}
    th, td {{ padding: 10px 9px; border-bottom: 1px solid #d9dee7; text-align: left; vertical-align: top; }}
    th {{ color: #667085; font-size: 12px; text-transform: uppercase; letter-spacing: .04em; background: #f8fafc; }}
    small {{ color: #667085; font-size: 12px; }}
    code {{ background: #eef2f7; padding: 2px 5px; border-radius: 5px; }}
    .badge {{ display: inline-flex; padding: 5px 9px; border-radius: 999px; background: #eaf2ff; color: #2364aa; font-weight: 700; font-size: 13px; margin: 3px 5px 3px 0; }}
    .good {{ color: #1b7f5f; }} .bad {{ color: #b42318; }}
    @media (max-width: 850px) {{ .span-4, .span-6, .span-12 {{ grid-column: span 12; }} }}
  </style>
</head>
<body>
  <header>
    <h1>Experimento recomendado: calibracion + drifting</h1>
    <p class="muted" style="color:#cbd5e1">Parametros aprendidos en {payload['calibration_window']['forecast_start']} a {payload['calibration_window']['forecast_end']}; evaluados en {payload['evaluation_window']['forecast_start']} a {payload['evaluation_window']['forecast_end']}.</p>
    <span class="badge">Offline</span>
    <span class="badge">Sin tocar produccion</span>
    <span class="badge">Time-aware</span>
  </header>
  <main>
    <section class="grid">
      <article class="panel metric span-4">
        <div class="label">Mejor variante por F1</div>
        <div class="value">{names[payload['best_by_f1']]}</div>
        <p class="muted">Comparado contra threshold 0,50.</p>
      </article>
      <article class="panel metric span-4">
        <div class="label">Factor drifting aprendido</div>
        <div class="value">{drift['factor']:.2f}x</div>
        <p class="muted">Predicho {fmt_pct(drift['avg_prediction'])}; real {fmt_pct(drift['actual_rate'])}.</p>
      </article>
      <article class="panel metric span-4">
        <div class="label">Resultado clave</div>
        <div class="value">{fmt_pct(variants[payload['best_by_f1']]['primary_metrics']['f1'])}</div>
        <p class="muted">F1 de la mejor variante.</p>
      </article>
    </section>

    <section class="grid">
      <article class="panel span-12">
        <h2>Comparacion de variantes</h2>
        <p class="muted">En Brier y log loss, los numeros pequenos son mejores. En PR AUC, precision, recall y F1, los numeros grandes son mejores. La segunda linea de cada celda muestra el cambio contra baseline.</p>
        <table>
          <thead>
            <tr><th>Variante</th><th>Brier</th><th>Log loss</th><th>PR AUC</th><th>Precision @ 0,50</th><th>Recall @ 0,50</th><th>F1 @ 0,50</th></tr>
          </thead>
          <tbody>{''.join(rows_html)}</tbody>
        </table>
      </article>
    </section>

    <section class="grid">
      <article class="panel span-6">
        <h2>Que se probo</h2>
        <p><strong>Calibracion por bucket:</strong> se aprendio una tabla que corrige cada decil de probabilidad segun la realidad observada en la ventana anterior.</p>
        <p><strong>Ajuste drifting:</strong> se aprendio un multiplicador para drivers <code>drifting</code> porque estaban subestimados.</p>
        <p><strong>Combinado:</strong> primero aplica el factor drifting y luego calibra por bucket usando la misma ventana anterior.</p>
      </article>
      <article class="panel span-6">
        <h2>Lectura operativa</h2>
        <p>{payload['interpretation']}</p>
        <p class="muted">Este experimento prueba ajustes sobre las probabilidades finales, no cambia aun la formula productiva. Si se adopta, el siguiente paso es incorporar el ajuste como capa offline/feature flag y repetir backtests en varias semanas.</p>
      </article>
    </section>

    <section class="grid">
      <article class="panel span-12">
        <h2>Tabla de calibracion aprendida</h2>
        <table>
          <thead><tr><th>Bucket</th><th>Muestras</th><th>Prediccion promedio</th><th>Tasa real</th><th>Probabilidad calibrada</th></tr></thead>
          <tbody>{''.join(bucket_rows)}</tbody>
        </table>
      </article>
    </section>
  </main>
</body>
</html>
"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(html, encoding="utf-8")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run offline probability experiments.")
    parser.add_argument("--end-date", default="2026-06-23")
    parser.add_argument("--calibration-end-date", default=None)
    parser.add_argument("--output-dir", default=str(DEFAULT_EVAL_DIR))
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    load_env()

    eval_end = dt.date.fromisoformat(args.end_date)
    calibration_end = (
        dt.date.fromisoformat(args.calibration_end_date)
        if args.calibration_end_date
        else eval_end - dt.timedelta(days=5)
    )

    calibration_rows, calibration_meta = fetch_redshift_backtest_rows(
        end_date=calibration_end.isoformat(),
        start_date=None,
    )
    evaluation_rows, evaluation_meta = fetch_redshift_backtest_rows(
        end_date=eval_end.isoformat(),
        start_date=None,
    )

    bucket_table = learn_bucket_calibration(calibration_rows)
    drifting = learn_drifting_factor(calibration_rows)
    drift_factor = float(drifting["factor"])

    baseline_rows = evaluation_rows
    bucket_rows = apply_bucket_calibration(evaluation_rows, bucket_table)
    drifting_rows = apply_drifting_factor(evaluation_rows, drift_factor)

    calibration_after_drift = apply_drifting_factor(calibration_rows, drift_factor)
    combined_bucket_table = learn_bucket_calibration(calibration_after_drift)
    combined_rows = apply_bucket_calibration(drifting_rows, combined_bucket_table)

    variants = {
        "baseline": variant_summary(baseline_rows),
        "bucket_calibration": variant_summary(bucket_rows),
        "drifting_factor": variant_summary(drifting_rows),
        "combined": variant_summary(combined_rows),
    }
    baseline = variants["baseline"]
    for key, variant in variants.items():
        variant["delta_vs_baseline"] = (
            {
                "brier_score": 0.0,
                "log_loss": 0.0,
                "pr_auc": 0.0,
                "precision_at_0_50": 0.0,
                "recall_at_0_50": 0.0,
                "f1_at_0_50": 0.0,
            }
            if key == "baseline"
            else deltas(baseline, variant)
        )

    best_by_f1 = max(
        variants,
        key=lambda key: variants[key]["primary_metrics"]["f1"] or 0,
    )
    best_by_brier = min(
        variants,
        key=lambda key: variants[key]["scores"]["brier_score"] or 1,
    )

    interpretation = (
        "La variante ganadora por F1 indica si conviene priorizar el ajuste para "
        "decision binaria. La variante ganadora por Brier indica si la probabilidad "
        "quedo mas honesta como probabilidad. Si ambas coinciden, el cambio es un "
        "candidato fuerte; si no coinciden, conviene elegir segun el caso de uso."
    )

    payload = {
        "generated_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "experiment": "bucket_calibration_and_drifting_factor",
        "calibration_window": calibration_meta,
        "evaluation_window": evaluation_meta,
        "learned_parameters": {
            "bucket_calibration": bucket_table,
            "combined_bucket_calibration": combined_bucket_table,
            "drifting_factor": drifting,
            "calibration_blend": CALIBRATION_BLEND,
        },
        "variants": variants,
        "best_by_f1": best_by_f1,
        "best_by_brier": best_by_brier,
        "interpretation": interpretation,
    }

    output_dir = Path(args.output_dir)
    json_path = output_dir / "prob_model_experiment_results.json"
    html_path = output_dir / "prob_model_experiment_report.html"
    write_json(json_path, payload)
    write_html_report(html_path, payload)

    print(f"Wrote {json_path}")
    print(f"Wrote {html_path}")
    print(f"Best by F1: {best_by_f1}")
    print(f"Best by Brier: {best_by_brier}")
    for key, variant in variants.items():
        scores = variant["scores"]
        primary = variant["primary_metrics"]
        print(
            f"{key}: brier={scores['brier_score']} "
            f"log_loss={scores['log_loss']} pr_auc={scores['pr_auc']} "
            f"precision={primary['precision']} recall={primary['recall']} f1={primary['f1']}"
        )


if __name__ == "__main__":
    main()
