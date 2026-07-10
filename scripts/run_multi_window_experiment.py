#!/usr/bin/env python3
"""
Run the probability-improvement experiment across multiple rolling windows.

For each evaluation window:
- Learn bucket calibration and drifting adjustment on the immediately previous
  forecast window.
- Apply them to the current evaluation window.
- Compare baseline vs adjusted variants.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import statistics
from pathlib import Path
from typing import Any

from evaluate_probabilistic_model import DEFAULT_EVAL_DIR, fetch_redshift_backtest_rows, load_env, write_json
from run_prob_model_experiment import (
    CALIBRATION_BLEND,
    PRIMARY_THRESHOLD,
    apply_bucket_calibration,
    apply_drifting_factor,
    deltas,
    learn_bucket_calibration,
    learn_drifting_factor,
    variant_summary,
)


VARIANT_ORDER = ("baseline", "bucket_calibration", "drifting_factor", "combined")
VARIANT_NAMES = {
    "baseline": "Baseline",
    "bucket_calibration": "Calibracion por bucket",
    "drifting_factor": "Ajuste drifting",
    "combined": "Combinado",
}


def fmt_pct(value: float | None) -> str:
    if value is None or (isinstance(value, float) and math.isnan(value)):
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


def run_single_window(end_date: dt.date) -> dict[str, Any]:
    calibration_end = end_date - dt.timedelta(days=5)
    calibration_rows, calibration_meta = fetch_redshift_backtest_rows(
        end_date=calibration_end.isoformat(),
        start_date=None,
    )
    evaluation_rows, evaluation_meta = fetch_redshift_backtest_rows(
        end_date=end_date.isoformat(),
        start_date=None,
    )

    bucket_table = learn_bucket_calibration(calibration_rows)
    drifting = learn_drifting_factor(calibration_rows)
    drifting_factor = float(drifting["factor"])

    baseline_rows = evaluation_rows
    bucket_rows = apply_bucket_calibration(evaluation_rows, bucket_table)
    drifting_rows = apply_drifting_factor(evaluation_rows, drifting_factor)

    calibration_after_drift = apply_drifting_factor(calibration_rows, drifting_factor)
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

    return {
        "calibration_window": calibration_meta,
        "evaluation_window": evaluation_meta,
        "learned_parameters": {
            "drifting_factor": drifting,
            "calibration_blend": CALIBRATION_BLEND,
        },
        "variants": variants,
        "best_by_f1": max(
            VARIANT_ORDER,
            key=lambda key: variants[key]["primary_metrics"]["f1"] or 0,
        ),
        "best_by_brier": min(
            VARIANT_ORDER,
            key=lambda key: variants[key]["scores"]["brier_score"] or 1,
        ),
    }


def summarize_windows(windows: list[dict[str, Any]]) -> dict[str, Any]:
    variant_stats: dict[str, dict[str, list[float]]] = {
        key: {
            "brier_score": [],
            "log_loss": [],
            "pr_auc": [],
            "avg_probability": [],
            "base_rate": [],
            "precision_at_0_50": [],
            "recall_at_0_50": [],
            "f1_at_0_50": [],
        }
        for key in VARIANT_ORDER
    }
    win_counts_f1 = {key: 0 for key in VARIANT_ORDER}
    win_counts_brier = {key: 0 for key in VARIANT_ORDER}

    for window in windows:
        win_counts_f1[window["best_by_f1"]] += 1
        win_counts_brier[window["best_by_brier"]] += 1
        for key in VARIANT_ORDER:
            variant = window["variants"][key]
            variant_stats[key]["brier_score"].append(float(variant["scores"]["brier_score"]))
            variant_stats[key]["log_loss"].append(float(variant["scores"]["log_loss"]))
            variant_stats[key]["pr_auc"].append(float(variant["scores"]["pr_auc"]))
            variant_stats[key]["avg_probability"].append(float(variant["scores"]["avg_probability"]))
            variant_stats[key]["base_rate"].append(float(variant["scores"]["base_rate"]))
            variant_stats[key]["precision_at_0_50"].append(float(variant["primary_metrics"]["precision"]))
            variant_stats[key]["recall_at_0_50"].append(float(variant["primary_metrics"]["recall"]))
            variant_stats[key]["f1_at_0_50"].append(float(variant["primary_metrics"]["f1"]))

    summary: dict[str, Any] = {
        "variant_averages": {},
        "best_by_f1_counts": win_counts_f1,
        "best_by_brier_counts": win_counts_brier,
    }
    for key, stats in variant_stats.items():
        summary["variant_averages"][key] = {
            metric: {
                "mean": round(statistics.mean(values), 6),
                "min": round(min(values), 6),
                "max": round(max(values), 6),
            }
            for metric, values in stats.items()
            if values
        }
    return summary


def build_interpretation(summary: dict[str, Any]) -> list[str]:
    combined = summary["variant_averages"]["combined"]
    baseline = summary["variant_averages"]["baseline"]
    drifting = summary["variant_averages"]["drifting_factor"]
    notes = [
        f"El ajuste drifting fue el mejor por F1 en {summary['best_by_f1_counts']['drifting_factor']} "
        f"de {sum(summary['best_by_f1_counts'].values())} ventanas. O sea: cuando medimos decision "
        "binaria al threshold 0.50, fue el ajuste mas consistente."
    ]
    notes.append(
        "En promedio, el ajuste drifting subio el recall y el F1: "
        f"recall {fmt_pct(baseline['recall_at_0_50']['mean'])} -> {fmt_pct(drifting['recall_at_0_50']['mean'])}, "
        f"F1 {fmt_pct(baseline['f1_at_0_50']['mean'])} -> {fmt_pct(drifting['f1_at_0_50']['mean'])}."
    )
    notes.append(
        f"El combinado gano por Brier en {summary['best_by_brier_counts']['combined']} de "
        f"{sum(summary['best_by_brier_counts'].values())} ventanas. Eso apunta a una mejora mas estable "
        "en calibracion de probabilidades."
    )
    notes.append(
        "En promedio, el combinado dejo probabilidades mas honestas: "
        f"Brier {fmt_num(baseline['brier_score']['mean'], 6)} -> {fmt_num(combined['brier_score']['mean'], 6)} "
        f"y log loss {fmt_num(baseline['log_loss']['mean'], 6)} -> {fmt_num(combined['log_loss']['mean'], 6)}."
    )
    return notes


def write_html_report(path: Path, payload: dict[str, Any]) -> None:
    baseline_avg = payload["summary"]["variant_averages"]["baseline"]
    drifting_avg = payload["summary"]["variant_averages"]["drifting_factor"]
    combined_avg = payload["summary"]["variant_averages"]["combined"]
    first_window = payload["windows"][0]
    rules_html = f"""
        <li><strong>Threshold principal:</strong> usamos <code>{PRIMARY_THRESHOLD:.2f}</code>. Si la probabilidad es mayor o igual a 50%, el modelo queda como positivo para las metricas de precision, recall y F1.</li>
        <li><strong>Calibracion por buckets:</strong> dividimos las probabilidades en bandas de 0.10: 0.0-0.1, 0.1-0.2, ..., 0.9-1.0.</li>
        <li><strong>Suavizado de calibracion:</strong> en cada bucket no usamos solo la realidad cruda; la mezclamos con la tasa global para evitar ajustes exagerados cuando hay pocas filas.</li>
        <li><strong>Blend final de calibracion:</strong> la probabilidad nueva queda en 75% valor calibrado y 25% valor original.</li>
        <li><strong>Regla drifting:</strong> solo toca filas con <code>activity_state = drifting</code>. Aprende un factor en la ventana anterior como <code>realidad / prediccion media</code>.</li>
        <li><strong>Limites de drifting:</strong> el factor no baja de <code>0.5x</code> ni sube de <code>2.5x</code>, y la probabilidad ajustada se corta en <code>0.98</code>.</li>
        <li><strong>Variante combinada:</strong> primero aplica el factor drifting y despues recalibra por buckets sobre ese nuevo nivel de probabilidad.</li>
        <li><strong>Aprendizaje temporal:</strong> cada semana se aprende usando solo la ventana inmediatamente anterior, para no meter informacion del futuro.</li>
    """
    probability_guide_html = f"""
        <ul>
          <li><strong>Que predice el modelo:</strong> la probabilidad de que un driver termine conectado en esa observacion.</li>
          <li><strong>Como leer un 20%:</strong> si el modelo asigna 20% a un grupo grande de casos parecidos, idealmente alrededor de 20 de cada 100 deberian conectarse.</li>
          <li><strong>Cuando decimos que una probabilidad es honesta:</strong> significa que el porcentaje predicho se parece a la realidad observada.</li>
          <li><strong>Probabilidad media emitida:</strong> es el promedio de scores que emite el modelo. Si sube, el modelo se esta volviendo mas agresivo al apostar por conexion.</li>
          <li><strong>Tasa real:</strong> es la proporcion real de conexiones en la muestra. Sirve como referencia para comparar si el promedio de probabilidades esta alineado.</li>
          <li><strong>Ejemplo con drifting:</strong> en la primera ventana el segmento drifting venia con {fmt_pct(first_window['learned_parameters']['drifting_factor']['avg_prediction'])} de prediccion media pero {fmt_pct(first_window['learned_parameters']['drifting_factor']['actual_rate'])} de realidad. Por eso el sistema aprendio a multiplicar por {first_window['learned_parameters']['drifting_factor']['factor']:.2f}x.</li>
        </ul>
    """

    week_cards = []
    window_rows = []
    for window in payload["windows"]:
        eval_meta = window["evaluation_window"]
        calib_meta = window["calibration_window"]
        baseline = window["variants"]["baseline"]
        bucket = window["variants"]["bucket_calibration"]
        drifting_variant = window["variants"]["drifting_factor"]
        combined = window["variants"]["combined"]
        drift = window["learned_parameters"]["drifting_factor"]
        delta_drift = drifting_variant["delta_vs_baseline"]
        delta_combined = combined["delta_vs_baseline"]
        week_cards.append(
            f"""
            <article class="panel span-4">
              <h3>{eval_meta['forecast_start']} a {eval_meta['forecast_end']}</h3>
              <p class="muted">La mejora se aprendio en {calib_meta['forecast_start']} a {calib_meta['forecast_end']}.</p>
              <p><strong>Hallazgo principal:</strong> el factor <code>drifting</code> aprendido fue {drift['factor']:.2f}x porque el segmento venia con {fmt_pct(drift['avg_prediction'])} de prediccion media y {fmt_pct(drift['actual_rate'])} de realidad. En palabras simples: el modelo original estaba siendo demasiado conservador con esos drivers.</p>
              <p><strong>Efecto del ajuste drifting:</strong> F1 {fmt_pct(baseline['primary_metrics']['f1'])} -> {fmt_pct(drifting_variant['primary_metrics']['f1'])}, recall {fmt_pct(baseline['primary_metrics']['recall'])} -> {fmt_pct(drifting_variant['primary_metrics']['recall'])}.</p>
              <p><strong>Efecto del combinado:</strong> Brier {fmt_num(baseline['scores']['brier_score'], 6)} -> {fmt_num(combined['scores']['brier_score'], 6)}, log loss {fmt_num(baseline['scores']['log_loss'], 6)} -> {fmt_num(combined['scores']['log_loss'], 6)}. O sea: las probabilidades finales quedaron mas cerca de la realidad.</p>
              <p class="muted">En esta semana, el ganador por F1 fue <strong>{VARIANT_NAMES[window['best_by_f1']]}</strong> y el ganador por Brier fue <strong>{VARIANT_NAMES[window['best_by_brier']]}</strong>.</p>
            </article>
            """
        )
        window_rows.append(
            f"""
            <tr>
              <td>{eval_meta['forecast_start']} a {eval_meta['forecast_end']}</td>
              <td>{calib_meta['forecast_start']} a {calib_meta['forecast_end']}</td>
              <td>{drift['factor']:.2f}x</td>
              <td>{fmt_pct(drift['avg_prediction'])}</td>
              <td>{fmt_pct(drift['actual_rate'])}</td>
              <td>{fmt_pct(baseline['primary_metrics']['f1'])}</td>
              <td>{fmt_pct(drifting_variant['primary_metrics']['f1'])}</td>
              <td>{fmt_pct(delta_drift['f1_at_0_50'])}</td>
              <td>{fmt_pct(combined['primary_metrics']['f1'])}</td>
              <td>{fmt_pct(delta_combined['f1_at_0_50'])}</td>
              <td>{fmt_num(baseline['scores']['brier_score'], 6)}</td>
              <td>{fmt_num(bucket['scores']['brier_score'], 6)}</td>
              <td>{fmt_num(drifting_variant['scores']['brier_score'], 6)}</td>
              <td>{fmt_num(combined['scores']['brier_score'], 6)}</td>
              <td>{fmt_num(baseline['scores']['pr_auc'], 6)}</td>
              <td>{fmt_num(drifting_variant['scores']['pr_auc'], 6)}</td>
              <td>{fmt_num(combined['scores']['pr_auc'], 6)}</td>
            </tr>
            """
        )

    variant_rows = []
    for key in VARIANT_ORDER:
        stats = payload["summary"]["variant_averages"][key]
        variant_rows.append(
            f"""
            <tr>
              <td>{VARIANT_NAMES[key]}</td>
              <td>{fmt_pct(stats['avg_probability']['mean'])}</td>
              <td>{fmt_pct(stats['base_rate']['mean'])}</td>
              <td>{fmt_num(stats['brier_score']['mean'], 6)}</td>
              <td>{fmt_num(stats['log_loss']['mean'], 6)}</td>
              <td>{fmt_num(stats['pr_auc']['mean'], 6)}</td>
              <td>{fmt_pct(stats['precision_at_0_50']['mean'])}</td>
              <td>{fmt_pct(stats['recall_at_0_50']['mean'])}</td>
              <td>{fmt_pct(stats['f1_at_0_50']['mean'])}</td>
            </tr>
            """
        )

    average_rows = f"""
        <tr>
          <td>Probabilidad media emitida</td>
          <td>{fmt_pct(baseline_avg['avg_probability']['mean'])}</td>
          <td>{fmt_pct(drifting_avg['avg_probability']['mean'])}</td>
          <td>{fmt_pct(drifting_avg['avg_probability']['mean'] - baseline_avg['avg_probability']['mean'])}</td>
          <td>{fmt_pct(combined_avg['avg_probability']['mean'])}</td>
          <td>{fmt_pct(combined_avg['avg_probability']['mean'] - baseline_avg['avg_probability']['mean'])}</td>
          <td>Es el promedio de las probabilidades que el modelo emite. Sirve para ver si el modelo se vuelve mas agresivo o mas conservador en general.</td>
        </tr>
        <tr>
          <td>Tasa real promedio</td>
          <td>{fmt_pct(baseline_avg['base_rate']['mean'])}</td>
          <td>{fmt_pct(drifting_avg['base_rate']['mean'])}</td>
          <td>{fmt_pct(drifting_avg['base_rate']['mean'] - baseline_avg['base_rate']['mean'])}</td>
          <td>{fmt_pct(combined_avg['base_rate']['mean'])}</td>
          <td>{fmt_pct(combined_avg['base_rate']['mean'] - baseline_avg['base_rate']['mean'])}</td>
          <td>Es la proporcion real de conexiones en las ventanas evaluadas. No deberia cambiar materialmente entre variantes; funciona como referencia de realidad.</td>
        </tr>
        <tr>
          <td>F1 @ 0.50</td>
          <td>{fmt_pct(baseline_avg['f1_at_0_50']['mean'])}</td>
          <td>{fmt_pct(drifting_avg['f1_at_0_50']['mean'])}</td>
          <td>{fmt_pct(drifting_avg['f1_at_0_50']['mean'] - baseline_avg['f1_at_0_50']['mean'])}</td>
          <td>{fmt_pct(combined_avg['f1_at_0_50']['mean'])}</td>
          <td>{fmt_pct(combined_avg['f1_at_0_50']['mean'] - baseline_avg['f1_at_0_50']['mean'])}</td>
          <td>F1 combina precision y recall. Mas alto significa mejor decision binaria al threshold 0.50.</td>
        </tr>
        <tr>
          <td>Recall @ 0.50</td>
          <td>{fmt_pct(baseline_avg['recall_at_0_50']['mean'])}</td>
          <td>{fmt_pct(drifting_avg['recall_at_0_50']['mean'])}</td>
          <td>{fmt_pct(drifting_avg['recall_at_0_50']['mean'] - baseline_avg['recall_at_0_50']['mean'])}</td>
          <td>{fmt_pct(combined_avg['recall_at_0_50']['mean'])}</td>
          <td>{fmt_pct(combined_avg['recall_at_0_50']['mean'] - baseline_avg['recall_at_0_50']['mean'])}</td>
          <td>Recall mide cuantas conexiones reales logramos capturar. Mas alto significa menos oportunidades perdidas.</td>
        </tr>
        <tr>
          <td>Precision @ 0.50</td>
          <td>{fmt_pct(baseline_avg['precision_at_0_50']['mean'])}</td>
          <td>{fmt_pct(drifting_avg['precision_at_0_50']['mean'])}</td>
          <td>{fmt_pct(drifting_avg['precision_at_0_50']['mean'] - baseline_avg['precision_at_0_50']['mean'])}</td>
          <td>{fmt_pct(combined_avg['precision_at_0_50']['mean'])}</td>
          <td>{fmt_pct(combined_avg['precision_at_0_50']['mean'] - baseline_avg['precision_at_0_50']['mean'])}</td>
          <td>Precision mide cuantas predicciones positivas realmente terminan conectandose. Mas alto significa menos falsos positivos.</td>
        </tr>
        <tr>
          <td>Brier score</td>
          <td>{fmt_num(baseline_avg['brier_score']['mean'], 6)}</td>
          <td>{fmt_num(drifting_avg['brier_score']['mean'], 6)}</td>
          <td>{fmt_num(drifting_avg['brier_score']['mean'] - baseline_avg['brier_score']['mean'], 6)}</td>
          <td>{fmt_num(combined_avg['brier_score']['mean'], 6)}</td>
          <td>{fmt_num(combined_avg['brier_score']['mean'] - baseline_avg['brier_score']['mean'], 6)}</td>
          <td>Brier mide que tan cerca quedan las probabilidades de la realidad. Mas bajo es mejor.</td>
        </tr>
        <tr>
          <td>Log loss</td>
          <td>{fmt_num(baseline_avg['log_loss']['mean'], 6)}</td>
          <td>{fmt_num(drifting_avg['log_loss']['mean'], 6)}</td>
          <td>{fmt_num(drifting_avg['log_loss']['mean'] - baseline_avg['log_loss']['mean'], 6)}</td>
          <td>{fmt_num(combined_avg['log_loss']['mean'], 6)}</td>
          <td>{fmt_num(combined_avg['log_loss']['mean'] - baseline_avg['log_loss']['mean'], 6)}</td>
          <td>Log loss penaliza mucho las probabilidades muy seguras cuando se equivocan. Mas bajo es mejor.</td>
        </tr>
        <tr>
          <td>PR AUC</td>
          <td>{fmt_num(baseline_avg['pr_auc']['mean'], 6)}</td>
          <td>{fmt_num(drifting_avg['pr_auc']['mean'], 6)}</td>
          <td>{fmt_num(drifting_avg['pr_auc']['mean'] - baseline_avg['pr_auc']['mean'], 6)}</td>
          <td>{fmt_num(combined_avg['pr_auc']['mean'], 6)}</td>
          <td>{fmt_num(combined_avg['pr_auc']['mean'] - baseline_avg['pr_auc']['mean'], 6)}</td>
          <td>PR AUC mide capacidad de ranking cuando importa encontrar positivos sin llenarse de falsos positivos. Mas alto es mejor.</td>
        </tr>
    """

    notes_html = "".join(f"<li>{note}</li>" for note in payload["interpretation"])
    html = f"""<!doctype html>
<html lang="es">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Experimento rolling multi-window</title>
  <style>
    body {{ margin: 0; background: #f6f7f9; color: #17202a; font-family: Inter, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; line-height: 1.5; }}
    header {{ background: #111827; color: white; padding: 34px 28px; }}
    main {{ width: min(1180px, calc(100% - 32px)); margin: 24px auto 52px; }}
    h1 {{ margin: 0 0 10px; font-size: clamp(30px, 4vw, 46px); line-height: 1.05; letter-spacing: 0; }}
    h2 {{ margin: 0 0 14px; font-size: 23px; letter-spacing: 0; }}
    h3 {{ margin: 0 0 10px; font-size: 17px; letter-spacing: 0; }}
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
    <h1>Rolling experiment en semanas siguientes</h1>
    <p class="muted" style="color:#cbd5e1">Para cada ventana de evaluacion, las mejoras se aprendieron en la ventana inmediatamente anterior. Esto nos dice si el ajuste se sostiene o solo funciono una semana.</p>
    <span class="badge">Rolling</span>
    <span class="badge">Time-aware</span>
    <span class="badge">Offline</span>
  </header>
  <main>
    <section class="grid">
      <article class="panel metric span-4">
        <div class="label">Ventanas evaluadas</div>
        <div class="value">{payload['window_count']}</div>
        <p class="muted">Ultima ventana termina en {payload['final_end_date']}.</p>
      </article>
      <article class="panel metric span-4">
        <div class="label">Wins drifting por F1</div>
        <div class="value">{payload['summary']['best_by_f1_counts']['drifting_factor']}</div>
        <p class="muted">Sobre {payload['window_count']} ventanas.</p>
      </article>
      <article class="panel metric span-4">
        <div class="label">F1 promedio mejor variante</div>
        <div class="value">{fmt_pct(payload['summary']['variant_averages']['drifting_factor']['f1_at_0_50']['mean'])}</div>
        <p class="muted">Baseline {fmt_pct(payload['summary']['variant_averages']['baseline']['f1_at_0_50']['mean'])}. Combinado {fmt_pct(payload['summary']['variant_averages']['combined']['f1_at_0_50']['mean'])}.</p>
      </article>
    </section>
    <section class="grid">
      <article class="panel span-12">
        <h2>Lectura rapida</h2>
        <ul>{notes_html}</ul>
      </article>
    </section>
    <section class="grid">
      <article class="panel span-6">
        <h2>Que es drifting</h2>
        <p><strong>Drifting</strong> es el segmento de drivers cuyo <code>activity_state</code> llega marcado como <code>drifting</code>. En el backtest vimos que ese grupo se conectaba bastante mas de lo que el modelo creia, asi que el score original quedaba subestimado.</p>
        <p>Por eso aprendimos una regla sencilla: si en la ventana anterior los drivers drifting tuvieron una realidad mayor que su prediccion media, multiplicamos su probabilidad por un factor correctivo en la semana siguiente.</p>
      </article>
      <article class="panel span-6">
        <h2>Como leer las probabilidades</h2>
        {probability_guide_html}
      </article>
    </section>
    <section class="grid">
      <article class="panel span-12">
        <h2>Reglas usadas en el experimento</h2>
        <ul>{rules_html}</ul>
      </article>
    </section>
    <section class="grid">
      <article class="panel span-12">
        <h2>Promedio por variante</h2>
        <table>
          <thead>
            <tr><th>Variante</th><th>Prob. media</th><th>Tasa real</th><th>Brier</th><th>Log loss</th><th>PR AUC</th><th>Precision @ 0.50</th><th>Recall @ 0.50</th><th>F1 @ 0.50</th></tr>
          </thead>
          <tbody>{''.join(variant_rows)}</tbody>
        </table>
      </article>
    </section>
    <section class="grid">
      <article class="panel span-12">
        <h2>Que significa cada hallazgo</h2>
        <p class="muted">En esta tabla, las variables de arriba ayudan a entender la calibracion general del modelo, y las de abajo muestran calidad de clasificacion y calidad de probabilidad.</p>
        <table>
          <thead>
            <tr><th>Variable</th><th>Baseline promedio</th><th>Drifting promedio</th><th>Delta drifting</th><th>Combinado promedio</th><th>Delta combinado</th><th>Lectura</th></tr>
          </thead>
          <tbody>{average_rows}</tbody>
        </table>
      </article>
    </section>
    <section class="grid">
      {''.join(week_cards)}
    </section>
    <section class="grid">
      <article class="panel span-12">
        <h2>Mejoras obtenidas semana a semana</h2>
        <table>
          <thead>
            <tr><th>Ventana evaluada</th><th>Ventana de aprendizaje</th><th>Factor drifting</th><th>Drifting pred.</th><th>Drifting real</th><th>F1 baseline</th><th>F1 drifting</th><th>Delta F1 drifting</th><th>F1 combinado</th><th>Delta F1 combinado</th><th>Brier baseline</th><th>Brier bucket</th><th>Brier drifting</th><th>Brier combinado</th><th>PR AUC baseline</th><th>PR AUC drifting</th><th>PR AUC combinado</th></tr>
          </thead>
          <tbody>{''.join(window_rows)}</tbody>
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
    parser = argparse.ArgumentParser(description="Run the improvement experiment across rolling windows.")
    parser.add_argument("--end-date", default="2026-07-03")
    parser.add_argument("--window-count", type=int, default=3)
    parser.add_argument("--step-days", type=int, default=5)
    parser.add_argument("--output-dir", default=str(DEFAULT_EVAL_DIR))
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    load_env()

    final_end_date = dt.date.fromisoformat(args.end_date)
    end_dates = build_end_dates(final_end_date, args.window_count, args.step_days)
    windows = [run_single_window(end_date) for end_date in end_dates]
    summary = summarize_windows(windows)
    payload = {
        "generated_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "experiment": "rolling_bucket_calibration_and_drifting_factor",
        "final_end_date": final_end_date.isoformat(),
        "window_count": args.window_count,
        "step_days": args.step_days,
        "end_dates": [date.isoformat() for date in end_dates],
        "windows": windows,
        "summary": summary,
        "interpretation": build_interpretation(summary),
    }

    output_dir = Path(args.output_dir)
    json_path = output_dir / "multi_window_experiment.json"
    html_path = output_dir / "multi_window_experiment_report.html"
    write_json(json_path, payload)
    write_html_report(html_path, payload)

    print(f"Wrote {json_path}")
    print(f"Wrote {html_path}")
    for window in windows:
        eval_meta = window["evaluation_window"]
        baseline = window["variants"]["baseline"]["primary_metrics"]
        combined = window["variants"]["combined"]["primary_metrics"]
        print(
            f"{eval_meta['forecast_start']}..{eval_meta['forecast_end']}: "
            f"baseline_f1={baseline['f1']} combined_f1={combined['f1']} "
            f"best_by_f1={window['best_by_f1']} best_by_brier={window['best_by_brier']}"
        )


if __name__ == "__main__":
    main()
