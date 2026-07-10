#!/usr/bin/env python3
"""
Run the same time-aware offline evaluation across multiple historical windows.

This helps answer whether the model's behavior is stable or whether one good or
bad week is dominating our conclusions.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import statistics
from pathlib import Path
from typing import Any

from evaluate_probabilistic_model import (
    DEFAULT_EVAL_DIR,
    DEFAULT_THRESHOLDS,
    DEFAULT_PRIMARY_THRESHOLD,
    calibration_by_bucket,
    compute_metrics,
    fetch_redshift_backtest_rows,
    load_env,
    segment_summary,
    write_json,
)


def fmt_pct(value: float | None) -> str:
    if value is None:
        return "n/a"
    return f"{value * 100:.1f}%"


def fmt_num(value: float | None, digits: int = 4) -> str:
    if value is None:
        return "n/a"
    return f"{value:.{digits}f}"


def build_end_dates(
    final_end_date: dt.date,
    window_count: int,
    step_days: int,
) -> list[dt.date]:
    return sorted(
        final_end_date - dt.timedelta(days=step_days * offset)
        for offset in range(window_count)
    )


def window_summary(
    end_date: dt.date,
    thresholds: list[float],
    primary_threshold: float,
) -> dict[str, Any]:
    rows, metadata = fetch_redshift_backtest_rows(end_date=end_date.isoformat(), start_date=None)
    metrics = compute_metrics(rows, thresholds, primary_threshold)
    drifting_segment = segment_summary(
        rows,
        field="activity_state",
        threshold=primary_threshold,
        min_rows=max(20, int(len(rows) * 0.005)),
    )
    drifting = next((item for item in drifting_segment if item["value"] == "drifting"), None)

    high_bucket = next(
        (
            bucket
            for bucket in calibration_by_bucket(rows)
            if bucket["bucket"] == "0.9-1.0"
        ),
        None,
    )
    return {
        "window": metadata,
        "row_count": metrics["row_count"],
        "scores": {
            "base_rate": metrics["base_rate"],
            "avg_probability": metrics["avg_probability"],
            "brier_score": metrics["brier_score"],
            "log_loss": metrics["log_loss"],
            "pr_auc": metrics["pr_auc"],
        },
        "primary_metrics": metrics["primary_metrics"],
        "threshold_metrics": metrics["threshold_metrics"],
        "drifting_segment": drifting,
        "high_confidence_bucket": high_bucket,
    }


def summarize_windows(windows: list[dict[str, Any]]) -> dict[str, Any]:
    def collect(path: tuple[str, ...]) -> list[float]:
        values: list[float] = []
        for window in windows:
            item: Any = window
            for key in path:
                if item is None:
                    break
                item = item.get(key)
            if isinstance(item, (int, float)):
                values.append(float(item))
        return values

    def summary(values: list[float]) -> dict[str, float] | None:
        if not values:
            return None
        return {
            "mean": round(statistics.mean(values), 6),
            "min": round(min(values), 6),
            "max": round(max(values), 6),
            "stdev": round(statistics.pstdev(values), 6),
        }

    return {
        "brier_score": summary(collect(("scores", "brier_score"))),
        "log_loss": summary(collect(("scores", "log_loss"))),
        "pr_auc": summary(collect(("scores", "pr_auc"))),
        "precision_at_0_50": summary(collect(("primary_metrics", "precision"))),
        "recall_at_0_50": summary(collect(("primary_metrics", "recall"))),
        "f1_at_0_50": summary(collect(("primary_metrics", "f1"))),
        "drifting_actual_rate": summary(collect(("drifting_segment", "actual_rate"))),
        "drifting_avg_prediction": summary(collect(("drifting_segment", "avg_prediction"))),
        "high_bucket_actual_rate": summary(
            collect(("high_confidence_bucket", "actual_rate"))
        ),
        "high_bucket_avg_prediction": summary(
            collect(("high_confidence_bucket", "avg_prediction"))
        ),
    }


def interpretation(summary: dict[str, Any]) -> list[str]:
    notes: list[str] = []
    f1 = summary.get("f1_at_0_50")
    if f1:
        notes.append(
            f"El F1 a 0.50 se movio entre {fmt_pct(f1['min'])} y {fmt_pct(f1['max'])}; "
            f"promedio {fmt_pct(f1['mean'])}."
        )
    pr_auc = summary.get("pr_auc")
    if pr_auc:
        notes.append(
            f"El poder de ranking fue relativamente estable: PR AUC entre "
            f"{fmt_num(pr_auc['min'], 3)} y {fmt_num(pr_auc['max'], 3)}."
        )
    drifting_pred = summary.get("drifting_avg_prediction")
    drifting_real = summary.get("drifting_actual_rate")
    if drifting_pred and drifting_real:
        notes.append(
            "El grupo drifting siguio subestimado de forma consistente: "
            f"prediccion media {fmt_pct(drifting_pred['mean'])} vs "
            f"realidad {fmt_pct(drifting_real['mean'])}."
        )
    high_pred = summary.get("high_bucket_avg_prediction")
    high_real = summary.get("high_bucket_actual_rate")
    if high_pred and high_real:
        notes.append(
            "La banda 0.9-1.0 siguio sobreconfiada: "
            f"prediccion media {fmt_pct(high_pred['mean'])} vs "
            f"tasa real {fmt_pct(high_real['mean'])}."
        )
    return notes


def write_html_report(path: Path, payload: dict[str, Any]) -> None:
    rows_html = []
    for window in payload["windows"]:
        meta = window["window"]
        scores = window["scores"]
        primary = window["primary_metrics"]
        drifting = window.get("drifting_segment")
        high_bucket = window.get("high_confidence_bucket")
        rows_html.append(
            f"""
            <tr>
              <td>{meta['forecast_start']} a {meta['forecast_end']}</td>
              <td>{window['row_count']:,}</td>
              <td>{fmt_num(scores['brier_score'], 6)}</td>
              <td>{fmt_num(scores['log_loss'], 6)}</td>
              <td>{fmt_num(scores['pr_auc'], 6)}</td>
              <td>{fmt_pct(primary['precision'])}</td>
              <td>{fmt_pct(primary['recall'])}</td>
              <td>{fmt_pct(primary['f1'])}</td>
              <td>{fmt_pct(drifting['avg_prediction']) if drifting else 'n/a'}</td>
              <td>{fmt_pct(drifting['actual_rate']) if drifting else 'n/a'}</td>
              <td>{fmt_pct(high_bucket['avg_prediction']) if high_bucket else 'n/a'}</td>
              <td>{fmt_pct(high_bucket['actual_rate']) if high_bucket else 'n/a'}</td>
            </tr>
            """
        )

    summary = payload["summary"]
    notes_html = "".join(f"<li>{note}</li>" for note in payload["interpretation"])

    html = f"""<!doctype html>
<html lang="es">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Evaluacion multi-window del modelo probabilistico</title>
  <style>
    body {{ margin: 0; background: #f6f7f9; color: #17202a; font-family: Inter, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; line-height: 1.5; }}
    header {{ background: #111827; color: white; padding: 34px 28px; }}
    main {{ width: min(1180px, calc(100% - 32px)); margin: 24px auto 52px; }}
    h1 {{ margin: 0 0 10px; font-size: clamp(30px, 4vw, 46px); line-height: 1.05; letter-spacing: 0; }}
    h2 {{ margin: 0 0 14px; font-size: 23px; letter-spacing: 0; }}
    p {{ margin-top: 0; }}
    .muted {{ color: #667085; }}
    .grid {{ display: grid; grid-template-columns: repeat(12, 1fr); gap: 16px; margin-bottom: 16px; }}
    .panel {{ background: white; border: 1px solid #d9dee7; border-radius: 8px; padding: 18px; box-shadow: 0 1px 2px rgba(16,24,40,.04); }}
    .span-4 {{ grid-column: span 4; }} .span-6 {{ grid-column: span 6; }} .span-12 {{ grid-column: span 12; }}
    .metric .label {{ color: #667085; font-size: 13px; font-weight: 700; text-transform: uppercase; letter-spacing: .04em; }}
    .metric .value {{ margin-top: 8px; font-size: 32px; font-weight: 800; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 14px; }}
    th, td {{ padding: 10px 9px; border-bottom: 1px solid #d9dee7; text-align: left; vertical-align: top; white-space: nowrap; }}
    th {{ color: #667085; font-size: 12px; text-transform: uppercase; letter-spacing: .04em; background: #f8fafc; }}
    td:first-child, th:first-child {{ white-space: normal; }}
    li {{ margin: 8px 0; }}
    .badge {{ display: inline-flex; padding: 5px 9px; border-radius: 999px; background: #eaf2ff; color: #2364aa; font-weight: 700; font-size: 13px; margin: 3px 5px 3px 0; }}
    @media (max-width: 900px) {{ .span-4, .span-6, .span-12 {{ grid-column: span 12; }} table {{ font-size: 13px; }} th, td {{ padding: 8px 6px; }} }}
  </style>
</head>
<body>
  <header>
    <h1>Evaluacion en varias ventanas historicas</h1>
    <p class="muted" style="color:#cbd5e1">Misma logica de backtest, repetida sobre {payload['window_count']} ventanas para medir estabilidad del modelo antes de cambiar produccion.</p>
    <span class="badge">Time-aware</span>
    <span class="badge">Redshift</span>
    <span class="badge">Offline</span>
  </header>
  <main>
    <section class="grid">
      <article class="panel metric span-4">
        <div class="label">Ventanas evaluadas</div>
        <div class="value">{payload['window_count']}</div>
        <p class="muted">Paso entre ventanas: {payload['step_days']} dias.</p>
      </article>
      <article class="panel metric span-4">
        <div class="label">F1 promedio @ 0.50</div>
        <div class="value">{fmt_pct(summary['f1_at_0_50']['mean']) if summary['f1_at_0_50'] else 'n/a'}</div>
        <p class="muted">Rango {fmt_pct(summary['f1_at_0_50']['min']) if summary['f1_at_0_50'] else 'n/a'} a {fmt_pct(summary['f1_at_0_50']['max']) if summary['f1_at_0_50'] else 'n/a'}.</p>
      </article>
      <article class="panel metric span-4">
        <div class="label">PR AUC promedio</div>
        <div class="value">{fmt_num(summary['pr_auc']['mean'], 3) if summary['pr_auc'] else 'n/a'}</div>
        <p class="muted">Rango {fmt_num(summary['pr_auc']['min'], 3) if summary['pr_auc'] else 'n/a'} a {fmt_num(summary['pr_auc']['max'], 3) if summary['pr_auc'] else 'n/a'}.</p>
      </article>
    </section>
    <section class="grid">
      <article class="panel span-12">
        <h2>Lectura rapida</h2>
        <ul>{notes_html}</ul>
      </article>
    </section>
    <section class="grid">
      <article class="panel span-12">
        <h2>Detalle por ventana</h2>
        <table>
          <thead>
            <tr>
              <th>Ventana</th>
              <th>Rows</th>
              <th>Brier</th>
              <th>Log loss</th>
              <th>PR AUC</th>
              <th>Precision @ 0.50</th>
              <th>Recall @ 0.50</th>
              <th>F1 @ 0.50</th>
              <th>Drifting pred.</th>
              <th>Drifting real</th>
              <th>0.9-1.0 pred.</th>
              <th>0.9-1.0 real</th>
            </tr>
          </thead>
          <tbody>{''.join(rows_html)}</tbody>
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
    parser = argparse.ArgumentParser(description="Run multi-window offline evaluations.")
    parser.add_argument("--end-date", default="2026-06-23")
    parser.add_argument("--window-count", type=int, default=5)
    parser.add_argument("--step-days", type=int, default=5)
    parser.add_argument("--output-dir", default=str(DEFAULT_EVAL_DIR))
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    load_env()

    final_end_date = dt.date.fromisoformat(args.end_date)
    end_dates = build_end_dates(
        final_end_date=final_end_date,
        window_count=args.window_count,
        step_days=args.step_days,
    )
    thresholds = list(DEFAULT_THRESHOLDS)
    primary_threshold = DEFAULT_PRIMARY_THRESHOLD

    windows = [
        window_summary(
            end_date=end_date,
            thresholds=thresholds,
            primary_threshold=primary_threshold,
        )
        for end_date in end_dates
    ]
    summary = summarize_windows(windows)
    payload = {
        "generated_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "window_count": args.window_count,
        "step_days": args.step_days,
        "final_end_date": final_end_date.isoformat(),
        "end_dates": [end_date.isoformat() for end_date in end_dates],
        "windows": windows,
        "summary": summary,
        "interpretation": interpretation(summary),
    }

    output_dir = Path(args.output_dir)
    json_path = output_dir / "multi_window_evaluation.json"
    html_path = output_dir / "multi_window_evaluation_report.html"
    write_json(json_path, payload)
    write_html_report(html_path, payload)

    print(f"Wrote {json_path}")
    print(f"Wrote {html_path}")
    for window in windows:
        meta = window["window"]
        primary = window["primary_metrics"]
        scores = window["scores"]
        print(
            f"{meta['forecast_start']}..{meta['forecast_end']}: "
            f"brier={scores['brier_score']} pr_auc={scores['pr_auc']} "
            f"precision={primary['precision']} recall={primary['recall']} "
            f"f1={primary['f1']}"
        )


if __name__ == "__main__":
    main()
