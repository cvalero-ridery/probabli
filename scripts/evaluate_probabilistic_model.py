#!/usr/bin/env python3
"""
Evaluate prob-connect probabilistic forecasts against resolved connection actuals.

This script is intentionally offline/read-only: it can read predictions_history
plus v_driver_connections_resolved, or run a Redshift time-aware backtest that
generates predictions in memory. It writes files under data/evaluation and does
not modify production tables, endpoints, schedulers, or pipeline code.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import math
import os
import random
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse, urlunparse


REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_EVAL_DIR = REPO_ROOT / "data" / "evaluation"
DEFAULT_THRESHOLDS = (0.3, 0.5, 0.7)
DEFAULT_PRIMARY_THRESHOLD = 0.5

MODEL_CONTEXT = {
    "base_probability": (
        "P_base = (hist_count + recency_weight * recent_count) / "
        "(hist_denom + recency_weight * recent_denom), grouped by driver, "
        "weekday, context bucket, and hour."
    ),
    "bucket_fallback": (
        "If the primary date context bucket is sparse, the engine falls back "
        "to the next broader bucket before calculating the hourly probability."
    ),
    "behavioral_adjustments": [
        "Rolling blend: mix base probability with the driver's recent hourly rate.",
        "Tenure smoothing: blend low-tenure drivers toward the active fleet prior.",
        "Activity scaling: multiply by active/drifting/inactive confidence.",
    ],
    "primary_code": "backend/domain/services/prediction_engine.py",
}

BASE_EXPORT_COLUMNS = [
    "provider_id",
    "forecast_date",
    "hour_of_day",
    "run_date",
    "run_id",
    "probability",
    "actual_connected",
    "prediction_error",
    "probability_base",
    "probability_connected",
    "probability_rain_adjusted",
    "activity_state",
    "activity_confidence",
    "days_active_14d",
    "driver_tenure_days",
    "context_bucket",
    "used_bucket",
    "connection_source",
    "city",
    "rain_sensitivity",
    "rain_sensitivity_samples",
]


def load_env() -> None:
    """Load local env files when present.

    ``connect.txt`` is supported because this repo commonly keeps Redshift-only
    credentials there for offline work. Values already present in the shell win.
    """
    env_path = REPO_ROOT / ".env"
    if env_path.exists():
        try:
            from dotenv import load_dotenv
        except ImportError:
            pass
        else:
            load_dotenv(env_path)

    for fallback in ("context.txt", "connect.txt"):
        path = REPO_ROOT / fallback
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def running_inside_docker() -> bool:
    return Path("/.dockerenv").exists()


def normalize_database_url(url: str) -> str:
    """Return a psycopg2-compatible DSN.

    Local beta mode exposes the compose postgres service as localhost:5433, but
    .env commonly contains the in-network hostname postgres:5432. When the
    script is run on the host, transparently rewrite that default.
    """
    url = url.replace("postgresql+asyncpg://", "postgresql://")
    parsed = urlparse(url)
    if parsed.hostname == "postgres" and not running_inside_docker():
        username = quote(parsed.username or "", safe="")
        password = quote(parsed.password or "", safe="")
        auth = username
        if password:
            auth = f"{auth}:{password}"
        if auth:
            auth = f"{auth}@"
        parsed = parsed._replace(netloc=f"{auth}localhost:5433")
        return urlunparse(parsed)
    return url


def database_url_from_env(explicit_url: str | None) -> str:
    if explicit_url:
        return normalize_database_url(explicit_url)

    url = os.getenv("DATABASE_URL_SYNC") or os.getenv("DATABASE_URL")
    if url:
        return normalize_database_url(url)

    password = os.getenv("POSTGRES_PASSWORD")
    if password:
        user = os.getenv("POSTGRES_USER", "prob_connect")
        db_name = os.getenv("POSTGRES_DB", "prob_connect")
        return f"postgresql://{quote(user)}:{quote(password)}@localhost:5433/{quote(db_name)}"

    raise RuntimeError(
        "No database URL found. Set DATABASE_URL_SYNC, DATABASE_URL, or POSTGRES_PASSWORD."
    )


def connect(database_url: str):
    try:
        import psycopg2
        import psycopg2.extras
    except ImportError as exc:
        raise RuntimeError(
            "psycopg2 is required. Run: pip install -r backend/requirements.txt"
        ) from exc

    return psycopg2.connect(database_url, cursor_factory=psycopg2.extras.RealDictCursor)


def table_columns(cur: Any, table_name: str) -> set[str]:
    cur.execute(
        """
        SELECT column_name
        FROM information_schema.columns
        WHERE table_schema = 'public'
          AND table_name = %s
        """,
        (table_name,),
    )
    return {str(row["column_name"]) for row in cur.fetchall()}


def regclass_exists(cur: Any, object_name: str) -> bool:
    cur.execute("SELECT to_regclass(%s) AS object_name", (object_name,))
    row = cur.fetchone()
    return bool(row and row["object_name"])


def validate_probability_column(column: str, prediction_columns: set[str]) -> None:
    if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", column):
        raise ValueError(f"Invalid probability column name: {column}")
    if column not in prediction_columns:
        available = sorted(c for c in prediction_columns if c.startswith("probability"))
        raise ValueError(
            f"Column {column!r} does not exist in predictions_history. "
            f"Available probability columns: {available}"
        )
    if not column.startswith("probability"):
        raise ValueError("The selected probability column must start with 'probability'.")


def optional_selects(columns: set[str], alias: str, names: list[str]) -> list[str]:
    return [f"{alias}.{name}" for name in names if name in columns]


def fetch_evaluation_rows(
    database_url: str,
    probability_column: str,
    start_date: str | None,
    end_date: str | None,
    include_today: bool,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    conn = connect(database_url)
    try:
        with conn.cursor() as cur:
            if not regclass_exists(cur, "public.predictions_history"):
                raise RuntimeError("predictions_history does not exist. Run the pipeline first.")
            if not regclass_exists(cur, "public.v_driver_connections_resolved"):
                raise RuntimeError(
                    "v_driver_connections_resolved does not exist. Run: make init-pg"
                )

            prediction_columns = table_columns(cur, "predictions_history")
            driver_columns = table_columns(cur, "dim_drivers")
            validate_probability_column(probability_column, prediction_columns)

            prediction_optional = optional_selects(
                prediction_columns,
                "p",
                ["probability_rain_adjusted"],
            )
            driver_optional = optional_selects(
                driver_columns,
                "d",
                ["city", "rain_sensitivity", "rain_sensitivity_samples"],
            )

            where = [
                f"p.{probability_column} IS NOT NULL",
                "p.run_date <= p.forecast_date",
            ]
            params: list[Any] = []
            if not include_today:
                where.append("p.forecast_date < CURRENT_DATE")
            if start_date:
                where.append("p.forecast_date >= %s")
                params.append(start_date)
            if end_date:
                where.append("p.forecast_date <= %s")
                params.append(end_date)

            optional_prediction_sql = ""
            if prediction_optional:
                optional_prediction_sql = ",\n                " + ",\n                ".join(
                    prediction_optional
                )
            optional_driver_sql = ""
            if driver_optional:
                optional_driver_sql = ",\n            " + ",\n            ".join(driver_optional)

            query = f"""
            WITH selected_predictions AS (
                SELECT DISTINCT ON (p.provider_id, p.forecast_date, p.hour_of_day)
                    p.run_id,
                    p.run_date,
                    p.provider_id,
                    p.forecast_date,
                    p.hour_of_day,
                    p.probability_base,
                    p.probability_connected,
                    p.{probability_column} AS probability,
                    p.activity_state,
                    p.activity_confidence,
                    p.days_active_14d,
                    p.driver_tenure_days,
                    p.context_bucket,
                    p.used_bucket
                    {optional_prediction_sql}
                FROM predictions_history p
                WHERE {" AND ".join(where)}
                ORDER BY
                    p.provider_id,
                    p.forecast_date,
                    p.hour_of_day,
                    p.run_date DESC,
                    p.run_id DESC,
                    p.ctid DESC
            )
            SELECT
                sp.*,
                c.connected::INT AS actual_connected,
                c.source AS connection_source
                {optional_driver_sql}
            FROM selected_predictions sp
            JOIN v_driver_connections_resolved c
                ON  c.provider_id = sp.provider_id
                AND c.connection_date = sp.forecast_date
                AND c.hour_of_day = sp.hour_of_day
            LEFT JOIN dim_drivers d
                ON d.provider_id = sp.provider_id
            ORDER BY sp.forecast_date, sp.hour_of_day, sp.provider_id
            """
            cur.execute(query, params)
            rows = [coerce_row(dict(row)) for row in cur.fetchall()]

            metadata = {
                "prediction_columns": sorted(prediction_columns),
                "driver_columns_used": [col.split(".", 1)[1] for col in driver_optional],
            }
            return rows, metadata
    finally:
        conn.close()


class RedshiftEnvSettings:
    """Minimal settings object accepted by RedshiftAdapter."""

    def __init__(self) -> None:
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


def fetch_redshift_backtest_rows(
    end_date: str,
    start_date: str | None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Run a time-aware Redshift backtest and return joined prediction/actual rows.

    With the default 5-day forecast window, ``--end-date 2026-06-23`` means:
    treat 2026-06-19 as pipeline "today", train only on data available before
    that anchor, forecast 2026-06-19 through 2026-06-23, then join those
    forecasts to actual outcomes from Redshift.
    """
    backend_path = REPO_ROOT / "backend"
    if str(backend_path) not in sys.path:
        sys.path.insert(0, str(backend_path))

    import datetime as _dt

    from application.backtest_ecr_driver_weekly_profile import (
        _build_actuals,
        _run_predictions,
    )
    from infrastructure.config.pipeline_params import DEFAULT_PARAMS
    from infrastructure.database.redshift_adapter import RedshiftAdapter

    params = DEFAULT_PARAMS
    forecast_end = _dt.date.fromisoformat(end_date)
    if start_date:
        forecast_start = _dt.date.fromisoformat(start_date)
        days = (forecast_end - forecast_start).days + 1
        if days <= 0:
            raise ValueError("--start-date must be on or before --end-date")
        if days > params.forecast_days:
            raise ValueError(
                "Redshift backtest mode evaluates one production forecast window. "
                f"Date range has {days} days, but forecast_days={params.forecast_days}."
            )
    else:
        forecast_start = forecast_end - _dt.timedelta(days=params.forecast_days - 1)

    today = forecast_start
    hist_start = _dt.date(today.year, 1, 1)
    hist_end = today - _dt.timedelta(days=params.recency_window_days + 1)
    recent_start = today - _dt.timedelta(days=params.recency_window_days)
    recent_end = today - _dt.timedelta(days=1)
    no_hist_window = hist_end < hist_start

    settings = RedshiftEnvSettings()
    repo = RedshiftAdapter(settings)

    print(f"[Redshift backtest] cutoff end_date={forecast_end}")
    print(f"  Forecast   : {forecast_start} -> {forecast_end}")
    if no_hist_window:
        print("  Historical : (empty)")
        hist_rows: list[dict] = []
    else:
        print(f"  Historical : {hist_start} -> {hist_end}")
        hist_rows = repo.fetch_daily_rows(hist_start, hist_end)
        print(f"    historical rows: {len(hist_rows):,}")

    print(f"  Recent     : {recent_start} -> {recent_end}")
    recent_rows = repo.fetch_daily_rows(recent_start, recent_end)
    print(f"    recent rows: {len(recent_rows):,}")

    raw_rows = _run_predictions(
        today=today,
        hist_rows=hist_rows,
        recent_rows=recent_rows,
        hist_start=hist_start,
        hist_end=hist_end,
        recent_start=recent_start,
        recent_end=recent_end,
    )

    actual_rows = repo.fetch_daily_rows(forecast_start, forecast_end)
    actuals = _build_actuals(actual_rows)
    print(f"    actual daily rows: {len(actual_rows):,}")

    rows: list[dict[str, Any]] = []
    run_id = f"redshift_backtest_{today.isoformat()}_to_{forecast_end.isoformat()}"
    for row in raw_rows:
        fdate = str(row["forecast_date"])
        if fdate < forecast_start.isoformat() or fdate > forecast_end.isoformat():
            continue
        pid = int(row["provider_id"])
        hour = int(row["hour_of_day"])
        actual = actuals.get((pid, fdate, hour))
        if actual is None:
            continue
        probability = clamp_probability(float(row["probability_connected"]))
        actual_int = int(actual)
        rows.append({
            "provider_id": pid,
            "forecast_date": fdate,
            "hour_of_day": hour,
            "run_date": today.isoformat(),
            "run_id": run_id,
            "probability": probability,
            "actual_connected": actual_int,
            "prediction_error": round(probability - actual_int, 6),
            "probability_base": float(row.get("probability_base") or 0),
            "probability_connected": probability,
            "activity_state": row.get("activity_state", ""),
            "activity_confidence": row.get("activity_confidence", ""),
            "days_active_14d": row.get("days_active_14d", ""),
            "driver_tenure_days": row.get("driver_tenure_days", ""),
            "context_bucket": row.get("context_bucket", ""),
            "used_bucket": row.get("used_bucket", ""),
            "connection_source": "redshift",
        })

    metadata = {
        "mode": "redshift_backtest",
        "anchor_today": today.isoformat(),
        "forecast_start": forecast_start.isoformat(),
        "forecast_end": forecast_end.isoformat(),
        "hist_start": hist_start.isoformat(),
        "hist_end": hist_end.isoformat() if not no_hist_window else None,
        "recent_start": recent_start.isoformat(),
        "recent_end": recent_end.isoformat(),
        "historical_daily_rows": len(hist_rows),
        "recent_daily_rows": len(recent_rows),
        "actual_daily_rows": len(actual_rows),
    }
    return rows, metadata


def coerce_row(row: dict[str, Any]) -> dict[str, Any]:
    coerced: dict[str, Any] = {}
    for key, value in row.items():
        if isinstance(value, (dt.date, dt.datetime)):
            coerced[key] = value.isoformat()
        elif isinstance(value, bool):
            coerced[key] = int(value)
        elif value is None:
            coerced[key] = None
        else:
            coerced[key] = value
    coerced["probability"] = clamp_probability(float(coerced["probability"]))
    coerced["actual_connected"] = int(coerced["actual_connected"])
    coerced["prediction_error"] = round(
        coerced["probability"] - coerced["actual_connected"], 6
    )
    return coerced


def clamp_probability(value: float) -> float:
    if math.isnan(value):
        return 0.0
    return max(0.0, min(1.0, value))


def safe_div(numerator: float, denominator: float) -> float | None:
    if denominator == 0:
        return None
    return numerator / denominator


def round_optional(value: float | None, digits: int = 6) -> float | None:
    if value is None:
        return None
    return round(value, digits)


def threshold_metrics(rows: list[dict[str, Any]], threshold: float) -> dict[str, Any]:
    tp = fp = tn = fn = 0
    for row in rows:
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
    if precision is None or recall is None or precision + recall == 0:
        f1 = None
    else:
        f1 = 2 * precision * recall / (precision + recall)

    return {
        "threshold": threshold,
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


def average_precision(rows: list[dict[str, Any]]) -> float | None:
    positives = sum(int(row["actual_connected"]) for row in rows)
    negatives = len(rows) - positives
    if positives == 0 or negatives == 0:
        return None

    ranked = sorted(rows, key=lambda row: float(row["probability"]), reverse=True)
    tp = 0
    precision_sum = 0.0
    for idx, row in enumerate(ranked, start=1):
        if int(row["actual_connected"]) == 1:
            tp += 1
            precision_sum += tp / idx
    return precision_sum / positives


def brier_score(rows: list[dict[str, Any]]) -> float | None:
    if not rows:
        return None
    return sum(
        (float(row["probability"]) - int(row["actual_connected"])) ** 2 for row in rows
    ) / len(rows)


def log_loss(rows: list[dict[str, Any]], eps: float = 1e-15) -> float | None:
    if not rows:
        return None
    total = 0.0
    for row in rows:
        p = min(1 - eps, max(eps, float(row["probability"])))
        y = int(row["actual_connected"])
        total += y * math.log(p) + (1 - y) * math.log(1 - p)
    return -total / len(rows)


def calibration_by_bucket(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    buckets: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        bucket = min(9, int(float(row["probability"]) * 10))
        buckets[bucket].append(row)

    result = []
    for bucket in range(10):
        bucket_rows = buckets.get(bucket, [])
        if not bucket_rows:
            continue
        avg_prediction = sum(float(row["probability"]) for row in bucket_rows) / len(
            bucket_rows
        )
        actual_rate = sum(int(row["actual_connected"]) for row in bucket_rows) / len(
            bucket_rows
        )
        lo = bucket / 10
        hi = 1.0 if bucket == 9 else (bucket + 1) / 10
        result.append(
            {
                "bucket": f"{lo:.1f}-{hi:.1f}",
                "sample_size": len(bucket_rows),
                "avg_prediction": round(avg_prediction, 6),
                "actual_rate": round(actual_rate, 6),
                "residual": round(avg_prediction - actual_rate, 6),
            }
        )
    return result


def segment_summary(
    rows: list[dict[str, Any]],
    field: str,
    threshold: float,
    min_rows: int,
    limit: int = 12,
) -> list[dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        value = row.get(field)
        if value in (None, ""):
            value = "(missing)"
        groups[str(value)].append(row)

    summaries = []
    for value, group_rows in groups.items():
        if len(group_rows) < min_rows:
            continue
        avg_prediction = sum(float(row["probability"]) for row in group_rows) / len(
            group_rows
        )
        actual_rate = sum(int(row["actual_connected"]) for row in group_rows) / len(
            group_rows
        )
        tm = threshold_metrics(group_rows, threshold)
        summaries.append(
            {
                "value": value,
                "sample_size": len(group_rows),
                "avg_prediction": round(avg_prediction, 6),
                "actual_rate": round(actual_rate, 6),
                "residual": round(avg_prediction - actual_rate, 6),
                "brier_score": round_optional(brier_score(group_rows)),
                "precision": tm["precision"],
                "recall": tm["recall"],
                "f1": tm["f1"],
                "fp": tm["fp"],
                "fn": tm["fn"],
            }
        )

    return sorted(summaries, key=lambda item: abs(item["residual"]), reverse=True)[:limit]


def compute_metrics(
    rows: list[dict[str, Any]],
    thresholds: list[float],
    primary_threshold: float,
) -> dict[str, Any]:
    if not rows:
        return {
            "row_count": 0,
            "positive_count": 0,
            "negative_count": 0,
            "base_rate": None,
            "brier_score": None,
            "log_loss": None,
            "pr_auc": None,
            "threshold_metrics": {},
        }

    positives = sum(int(row["actual_connected"]) for row in rows)
    threshold_map = {
        f"{threshold:.2f}": threshold_metrics(rows, threshold) for threshold in thresholds
    }
    primary_key = f"{primary_threshold:.2f}"
    if primary_key not in threshold_map:
        threshold_map[primary_key] = threshold_metrics(rows, primary_threshold)

    return {
        "row_count": len(rows),
        "positive_count": positives,
        "negative_count": len(rows) - positives,
        "base_rate": round(positives / len(rows), 6),
        "avg_probability": round(
            sum(float(row["probability"]) for row in rows) / len(rows), 6
        ),
        "brier_score": round_optional(brier_score(rows)),
        "log_loss": round_optional(log_loss(rows)),
        "pr_auc": round_optional(average_precision(rows)),
        "pr_auc_method": "average_precision_step",
        "primary_threshold": primary_threshold,
        "primary_metrics": threshold_map[primary_key],
        "threshold_metrics": threshold_map,
    }


def temporal_split(
    rows: list[dict[str, Any]],
    test_fraction: float,
    min_split_dates: int,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    dates = sorted({str(row["forecast_date"]) for row in rows})
    if len(dates) < min_split_dates:
        return rows, {
            "applied": False,
            "reason": f"Need at least {min_split_dates} distinct forecast dates.",
            "distinct_dates": len(dates),
            "evaluation_date_start": dates[0] if dates else None,
            "evaluation_date_end": dates[-1] if dates else None,
        }

    split_idx = int(len(dates) * (1 - test_fraction))
    split_idx = min(max(split_idx, 1), len(dates) - 1)
    evaluation_dates = set(dates[split_idx:])
    evaluation_rows = [row for row in rows if str(row["forecast_date"]) in evaluation_dates]

    return evaluation_rows, {
        "applied": True,
        "test_fraction": test_fraction,
        "distinct_dates": len(dates),
        "train_date_start": dates[0],
        "train_date_end": dates[split_idx - 1],
        "evaluation_date_start": dates[split_idx],
        "evaluation_date_end": dates[-1],
        "evaluation_dates": dates[split_idx:],
    }


def select_false_positives(
    rows: list[dict[str, Any]], threshold: float, limit: int
) -> list[dict[str, Any]]:
    false_positives = [
        row
        for row in rows
        if float(row["probability"]) >= threshold and int(row["actual_connected"]) == 0
    ]
    false_positives.sort(
        key=lambda row: (float(row["probability"]), abs(float(row["prediction_error"]))),
        reverse=True,
    )
    return false_positives[:limit]


def select_false_negatives(
    rows: list[dict[str, Any]], threshold: float, limit: int
) -> list[dict[str, Any]]:
    false_negatives = [
        row
        for row in rows
        if float(row["probability"]) < threshold and int(row["actual_connected"]) == 1
    ]
    false_negatives.sort(
        key=lambda row: (float(row["probability"]), -abs(float(row["prediction_error"])))
    )
    return false_negatives[:limit]


def sample_predictions(
    rows: list[dict[str, Any]], sample_size: int, seed: int
) -> list[dict[str, Any]]:
    if len(rows) <= sample_size:
        return list(rows)
    rng = random.Random(seed)
    sample = rng.sample(rows, sample_size)
    return sorted(
        sample,
        key=lambda row: (
            str(row["forecast_date"]),
            int(row["hour_of_day"]),
            int(row["provider_id"]),
        ),
    )


def write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    columns = [col for col in BASE_EXPORT_COLUMNS if any(col in row for row in rows)]
    if not columns:
        columns = BASE_EXPORT_COLUMNS
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as file:
        json.dump(payload, file, indent=2, ensure_ascii=False)
        file.write("\n")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Evaluate prob-connect predictions against resolved actuals."
    )
    parser.add_argument("--database-url", default=None, help="Override PostgreSQL DSN.")
    parser.add_argument(
        "--source",
        choices=("postgres", "redshift-backtest"),
        default="postgres",
        help="Read historical predictions from Postgres or run a Redshift time-aware backtest.",
    )
    parser.add_argument(
        "--probability-column",
        default="probability_connected",
        help="predictions_history probability column to evaluate.",
    )
    parser.add_argument("--start-date", default=None, help="Forecast date lower bound.")
    parser.add_argument("--end-date", default=None, help="Forecast date upper bound.")
    parser.add_argument(
        "--include-today",
        action="store_true",
        help="Include today's actuals if present. Default evaluates completed dates only.",
    )
    parser.add_argument(
        "--thresholds",
        nargs="+",
        type=float,
        default=list(DEFAULT_THRESHOLDS),
        help="Thresholds for classification metrics.",
    )
    parser.add_argument(
        "--primary-threshold",
        type=float,
        default=DEFAULT_PRIMARY_THRESHOLD,
        help="Threshold used for false positive/negative exports.",
    )
    parser.add_argument(
        "--test-fraction",
        type=float,
        default=0.2,
        help="Tail fraction of dates used for temporal holdout.",
    )
    parser.add_argument(
        "--min-split-dates",
        type=int,
        default=4,
        help="Minimum distinct dates required to apply temporal split.",
    )
    parser.add_argument(
        "--max-error-rows",
        type=int,
        default=500,
        help="Max rows per false-positive/false-negative CSV.",
    )
    parser.add_argument(
        "--sample-size",
        type=int,
        default=500,
        help="Max rows in predictions_sample.csv.",
    )
    parser.add_argument("--seed", type=int, default=42, help="Sampling seed.")
    parser.add_argument(
        "--output-dir",
        default=str(DEFAULT_EVAL_DIR),
        help="Directory for evaluation artifacts.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    load_env()

    thresholds = sorted({clamp_probability(float(t)) for t in args.thresholds})
    primary_threshold = clamp_probability(float(args.primary_threshold))
    if primary_threshold not in thresholds:
        thresholds.append(primary_threshold)
        thresholds = sorted(thresholds)

    if args.source == "redshift-backtest":
        if not args.end_date:
            raise RuntimeError("--end-date is required with --source redshift-backtest")
        rows, source_metadata = fetch_redshift_backtest_rows(
            end_date=args.end_date,
            start_date=args.start_date,
        )
    else:
        database_url = database_url_from_env(args.database_url)
        rows, source_metadata = fetch_evaluation_rows(
            database_url=database_url,
            probability_column=args.probability_column,
            start_date=args.start_date,
            end_date=args.end_date,
            include_today=args.include_today,
        )
    if not rows:
        raise RuntimeError(
            "No joined prediction/actual rows found. Confirm predictions_history and "
            "driver_connections have overlapping completed dates."
        )

    if args.source == "redshift-backtest":
        evaluation_rows = rows
        split_metadata = {
            "applied": False,
            "reason": "Redshift backtest already uses one time-aware historical forecast window.",
            "evaluation_date_start": min(str(row["forecast_date"]) for row in rows),
            "evaluation_date_end": max(str(row["forecast_date"]) for row in rows),
        }
    else:
        evaluation_rows, split_metadata = temporal_split(
            rows,
            test_fraction=args.test_fraction,
            min_split_dates=args.min_split_dates,
        )
    min_segment_rows = max(20, int(len(evaluation_rows) * 0.005))

    overall_metrics = compute_metrics(rows, thresholds, primary_threshold)
    evaluation_metrics = compute_metrics(evaluation_rows, thresholds, primary_threshold)
    segment_fields = [
        "activity_state",
        "context_bucket",
        "used_bucket",
        "hour_of_day",
        "city",
    ]
    segments = {
        field: segment_summary(
            evaluation_rows,
            field=field,
            threshold=primary_threshold,
            min_rows=min_segment_rows,
        )
        for field in segment_fields
        if any(field in row for row in evaluation_rows)
    }

    metrics_payload = {
        "generated_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "source": {
            "mode": args.source,
            "prediction_table": (
                "generated_offline_from_redshift"
                if args.source == "redshift-backtest"
                else "predictions_history"
            ),
            "actuals_view": (
                "public.driver_connection_times_totals"
                if args.source == "redshift-backtest"
                else "v_driver_connections_resolved"
            ),
            "probability_column": args.probability_column,
            "completed_dates_only": not args.include_today,
            "date_filter": {
                "start_date": args.start_date,
                "end_date": args.end_date,
            },
        },
        "model_context": MODEL_CONTEXT,
        "source_metadata": source_metadata,
        "row_counts": {
            "joined_rows": len(rows),
            "evaluation_rows": len(evaluation_rows),
            "distinct_forecast_dates": len({str(row["forecast_date"]) for row in rows}),
            "distinct_drivers": len({int(row["provider_id"]) for row in rows}),
        },
        "temporal_split": split_metadata,
        "thresholds": thresholds,
        "primary_threshold": primary_threshold,
        "overall": overall_metrics,
        "evaluation": evaluation_metrics,
        "calibration_by_probability_bucket": calibration_by_bucket(evaluation_rows),
        "segments": segments,
    }

    output_dir = Path(args.output_dir)
    false_positives = select_false_positives(
        evaluation_rows,
        threshold=primary_threshold,
        limit=args.max_error_rows,
    )
    false_negatives = select_false_negatives(
        evaluation_rows,
        threshold=primary_threshold,
        limit=args.max_error_rows,
    )
    prediction_sample = sample_predictions(evaluation_rows, args.sample_size, args.seed)

    write_json(output_dir / "metrics.json", metrics_payload)
    write_csv(output_dir / "false_positives.csv", false_positives)
    write_csv(output_dir / "false_negatives.csv", false_negatives)
    write_csv(output_dir / "predictions_sample.csv", prediction_sample)

    primary = evaluation_metrics["primary_metrics"]
    print(f"Wrote evaluation artifacts to {output_dir}")
    print(f"Rows joined: {len(rows):,}; rows evaluated: {len(evaluation_rows):,}")
    print(
        "Primary threshold "
        f"{primary_threshold:.2f}: precision={primary['precision']} "
        f"recall={primary['recall']} f1={primary['f1']}"
    )
    print(
        "Scores: "
        f"brier={evaluation_metrics['brier_score']} "
        f"log_loss={evaluation_metrics['log_loss']} "
        f"pr_auc={evaluation_metrics['pr_auc']}"
    )


if __name__ == "__main__":
    main()
