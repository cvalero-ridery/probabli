"""
generate_ecr_driver_weekly_profile.py  —  Pipeline ECR v2

Arquitectura en 4 fases
───────────────────────
  Fase 1 · Base histórica
    Extrae datos diarios desde inicio de año hasta (hoy - RECENCY_WINDOW_DAYS).
    Calcula conteos de conexión por (conductor, día-semana, bucket-contexto, hora).

  Fase 2 · Corrección reciente
    Extrae los últimos RECENCY_WINDOW_DAYS días.
    Cada día reciente tiene peso RECENCY_WEIGHT veces el de un día histórico.
    Fórmula de blend (pseudo-conteo bayesiano):
      P = (hist_count + W * recent_count)
        / (hist_total_days + W * recent_total_days)

  Fase 3 · Proyección 5 días
    Siempre proyecta hoy + 4 días calendario.
    Cada día se clasifica con DayContext (post-quincena, feriado, bancario).
    Si el bucket primario tiene < MIN_BUCKET_DAYS históricos → fallback al
    bucket más general (ver ecr_config.DayContext.fallback_bucket).

  Fase 4 · Salida
    CSV raw + CSV summary + JS para la visualización HTML.
    Columnas nuevas vs v1: is_holiday, is_banking_holiday, context_bucket.

Dependencias
────────────
  ecr_config.py  (en el mismo directorio)
  psql en PATH
  connect.txt con REDSHIFT_HOST / PORT / USER / PASSWORD / DB
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import gzip
import os
import pickle
import sqlite3
import subprocess
from collections import defaultdict
from pathlib import Path

try:
    import psycopg2
    import psycopg2.extras
    _USE_PSYCOPG2 = True
except ImportError:
    _USE_PSYCOPG2 = False

from ecr_config import (
    ACTIVITY_WINDOW_DAYS,
    ACTIVITY_THRESHOLD_ACTIVE,
    CONFIDENCE_ACTIVE,
    CONFIDENCE_DRIFTING,
    CONFIDENCE_INACTIVE,
    FORECAST_DAYS,
    MIN_BUCKET_DAYS,
    RECENCY_WEIGHT,
    RECENCY_WINDOW_DAYS,
    ROLLING_BLEND_WEIGHT,
    ROLLING_WINDOW_DAYS,
    TENURE_MIN_DAYS,
    WEEKDAY_NAMES,
    DayContext,
    classify_date,
)

# ─────────────────────────────────────────────────────────────
#  Rutas  (todo vive en el mismo directorio del script)
# ─────────────────────────────────────────────────────────────

WORKSPACE    = Path(__file__).parent          # directorio del script
CONNECT_FILE = WORKSPACE / "connect.txt"
WEB_DIR      = WORKSPACE                      # JS/HTML en la misma carpeta
CACHE_DIR    = WORKSPACE / ".cache"
CACHE_DIR.mkdir(exist_ok=True)
HISTORY_DB   = WORKSPACE / "predictions_history.db"


# ─────────────────────────────────────────────────────────────
#  Historial de predicciones — SQLite
#
#  Cada corrida del pipeline guarda:
#    · prediction_runs  → metadato del run (ventanas, pesos, fecha)
#    · predictions      → probabilidad predicha por (conductor, fecha, hora)
#
#  Cuando en el futuro tengas datos reales de conexión, agregas:
#    · actuals          → (provider_id, date, hour, connected: 0/1)
#  y calibras con:
#    SELECT p.probability_connected, a.connected
#    FROM predictions p
#    JOIN actuals a USING (provider_id, forecast_date, hour_of_day)
#    WHERE p.run_id = (run más cercano a forecast_date)
# ─────────────────────────────────────────────────────────────

def init_history_db(db_path: Path = HISTORY_DB) -> None:
    """Crea las tablas e índices si no existen. Idempotente."""
    with sqlite3.connect(db_path) as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS prediction_runs (
                run_id                TEXT PRIMARY KEY,
                run_date              TEXT NOT NULL,
                hist_start            TEXT,
                hist_end              TEXT,
                recent_start          TEXT,
                recent_end            TEXT,
                recency_weight        REAL,
                driver_count          INTEGER,
                forecast_window_start TEXT,
                forecast_window_end   TEXT
            );

            CREATE TABLE IF NOT EXISTS predictions (
                run_id                TEXT    NOT NULL,
                provider_id           INTEGER NOT NULL,
                forecast_date         TEXT    NOT NULL,
                weekday_num           INTEGER,
                hour_of_day           INTEGER NOT NULL,
                is_post_quincena      INTEGER,   -- 0/1
                is_holiday            INTEGER,   -- 0/1
                is_banking_holiday    INTEGER,   -- 0/1
                context_bucket        TEXT,
                used_bucket           TEXT,
                probability_connected REAL,
                FOREIGN KEY (run_id) REFERENCES prediction_runs(run_id)
            );

            -- Índices para queries ML futuras
            CREATE INDEX IF NOT EXISTS idx_pred_run
                ON predictions (run_id);
            CREATE INDEX IF NOT EXISTS idx_pred_date
                ON predictions (forecast_date);
            CREATE INDEX IF NOT EXISTS idx_pred_provider_date
                ON predictions (provider_id, forecast_date);

            -- Historial de notificaciones push enviadas desde el front
            -- Permite cruzar con predictions para medir si el push aumentó
            -- la probabilidad de conexión en la hora objetivo.
            CREATE TABLE IF NOT EXISTS push_notifications (
                id               INTEGER PRIMARY KEY AUTOINCREMENT,
                sent_at          TEXT    NOT NULL,   -- ISO timestamp del envío
                target_date      TEXT    NOT NULL,   -- fecha objetivo del filtro
                target_hour      INTEGER NOT NULL,   -- hora objetivo del filtro (0-23)
                provider_id      INTEGER NOT NULL,
                mongo_id         TEXT    NOT NULL,
                title            TEXT,
                alert_text       TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_push_provider
                ON push_notifications (provider_id);
            CREATE INDEX IF NOT EXISTS idx_push_target
                ON push_notifications (target_date, target_hour);
        """)


def import_push_log(json_path: Path, db_path: Path = HISTORY_DB) -> int:
    """Importa el JSON de pushes exportado desde el browser a la tabla SQLite.

    El JSON tiene el formato generado por exportPushLog() en el HTML:
      [{sent_at, target_date, target_hour, provider_ids:[...], mongo_ids:[...], title, alert}, ...]

    Devuelve el número de filas insertadas. Es idempotente: no duplica registros
    que ya existan con el mismo (sent_at, provider_id).
    """
    import json as _json
    records = _json.loads(json_path.read_text(encoding="utf-8"))
    inserted = 0
    with sqlite3.connect(db_path) as conn:
        conn.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS idx_push_unique
            ON push_notifications (sent_at, provider_id)
        """)
        for entry in records:
            sent_at     = entry.get("sent_at", "")
            target_date = entry.get("target_date", "")
            target_hour = int(entry.get("target_hour") or 0)
            title       = entry.get("title", "")
            alert_text  = entry.get("alert", "")
            pids        = entry.get("provider_ids", [])
            mids        = entry.get("mongo_ids", [])
            for pid, mid in zip(pids, mids):
                try:
                    conn.execute(
                        """INSERT OR IGNORE INTO push_notifications
                           (sent_at, target_date, target_hour, provider_id, mongo_id, title, alert_text)
                           VALUES (?,?,?,?,?,?,?)""",
                        (sent_at, target_date, target_hour, int(pid), mid, title, alert_text),
                    )
                    inserted += conn.execute("SELECT changes()").fetchone()[0]
                except Exception as e:
                    print(f"  ⚠ Fila omitida ({pid}): {e}")
    return inserted


def save_to_history(
    run_meta: dict,
    raw_rows: list[dict],
    db_path: Path = HISTORY_DB,
) -> str:
    """Guarda el run y sus predicciones en el historial. Devuelve run_id.

    Es atómico: si algo falla, no queda basura a medio guardar.
    No lanza excepción — si el DB falla, solo imprime warning para no
    interrumpir la corrida principal.
    """
    import datetime as _dt
    run_id = _dt.datetime.now().isoformat(timespec="seconds")
    try:
        with sqlite3.connect(db_path) as conn:
            conn.execute(
                "INSERT INTO prediction_runs VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    run_id,
                    run_meta["run_date"],
                    run_meta["hist_start"],
                    run_meta["hist_end"],
                    run_meta["recent_start"],
                    run_meta["recent_end"],
                    run_meta["recency_weight"],
                    run_meta["driver_count"],
                    run_meta["forecast_window_start"],
                    run_meta["forecast_window_end"],
                ),
            )
            conn.executemany(
                "INSERT INTO predictions VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                [
                    (
                        run_id,
                        int(row["provider_id"]),
                        row["forecast_date"],
                        int(row["weekday_num"]),
                        int(row["hour_of_day"]),
                        1 if row.get("is_post_quincena")   == "true" else 0,
                        1 if row.get("is_holiday")          == "true" else 0,
                        1 if row.get("is_banking_holiday")  == "true" else 0,
                        row.get("context_bucket", ""),
                        row.get("used_bucket", ""),
                        float(row["probability_connected"]),
                    )
                    for row in raw_rows
                ],
            )
        print(f"  ✓ Historial  → {db_path.name}  (run_id={run_id}, {len(raw_rows):,} filas)")
    except Exception as exc:
        print(f"  ⚠ No se pudo guardar historial: {exc}")
    return run_id


# ─────────────────────────────────────────────────────────────
#  DB — conexión y utilidades
# ─────────────────────────────────────────────────────────────

def parse_connect_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip()
    return values


def _get_pg_conn(conn: dict[str, str]):
    """Devuelve una conexión psycopg2 a Redshift."""
    if not _USE_PSYCOPG2:
        raise RuntimeError("psycopg2 no está instalado. Ejecuta: pip install psycopg2-binary")
    return psycopg2.connect(
        host=conn["REDSHIFT_HOST"],
        port=int(conn["REDSHIFT_PORT"]),
        dbname=conn["REDSHIFT_DB"],
        user=conn["REDSHIFT_USER"],
        password=conn["REDSHIFT_PASSWORD"],
        connect_timeout=30,
        options="-c statement_timeout=300000",   # 5 min máx por query
    )


def run_psql_rows(sql: str, conn: dict[str, str]) -> list[dict[str, str]]:
    """Ejecuta SQL y devuelve lista de dicts (una fila = un dict)."""
    with _get_pg_conn(conn) as pg:
        with pg.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(sql)
            rows = cur.fetchall()
    # Convertir RealDict → dict normal con valores string (compat. con el resto del código)
    return [{k: str(v) if v is not None else "" for k, v in row.items()} for row in rows]


def run_psql_csv(sql: str, output_path: Path, conn: dict[str, str]) -> None:
    """Ejecuta SQL y guarda el resultado en CSV."""
    rows = run_psql_rows(sql, conn)
    if not rows:
        output_path.write_text("")
        return
    with output_path.open("w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)


# ─────────────────────────────────────────────────────────────
#  Caché de datos históricos
#
#  El histórico (año entero) se extrae UNA SOLA VEZ por día:
#  se guarda en .cache/hist_{hist_end}.pkl.gz con gzip+pickle.
#  Las siguientes corridas del mismo día cargan del caché en ~1 s
#  en lugar de ~60 s de consulta a Redshift.
#  El caché del día anterior se borra automáticamente.
# ─────────────────────────────────────────────────────────────

CACHE_VERSION = "v2"   # incrementar si cambia el schema del SQL


def _cache_path(hist_end: dt.date) -> Path:
    return CACHE_DIR / f"hist_{hist_end.isoformat()}_{CACHE_VERSION}.pkl.gz"


def load_hist_cache(hist_end: dt.date) -> list[dict[str, str]] | None:
    """Devuelve las filas del caché si existe para hist_end, si no None."""
    path = _cache_path(hist_end)
    if path.exists():
        with gzip.open(path, "rb") as f:
            return pickle.load(f)
    return None


def save_hist_cache(hist_end: dt.date, rows: list[dict[str, str]]) -> None:
    """Guarda las filas en caché y limpia cachés de días anteriores."""
    path = _cache_path(hist_end)
    with gzip.open(path, "wb") as f:
        pickle.dump(rows, f, protocol=pickle.HIGHEST_PROTOCOL)
    # Borrar cachés de otros días para no acumular archivos
    for old in CACHE_DIR.glob("hist_*.pkl.gz"):
        if old != path:
            old.unlink(missing_ok=True)


# ─────────────────────────────────────────────────────────────
#  SQL — extracción de datos diarios
# ─────────────────────────────────────────────────────────────

def extract_daily_sql(start_date: str, end_date: str) -> str:
    """Una fila por (conductor, día) con 24 flags binarios de conexión por hora.

    Esto es la materia prima tanto para la base histórica como para la
    corrección reciente. Se llama dos veces con rangos de fecha distintos.
    """
    hour_columns = ",\n        ".join(
        f"MAX(CASE WHEN COALESCE(dctt.hour_{h}, 0) > 0 THEN 1 ELSE 0 END) AS hour_{h}"
        for h in range(24)
    )
    return f"""
SELECT
    dctt.provider_id,
    MAX(p.mongo_id) AS mongo_id,
    dctt.created_at_vzla::date AS observed_date,
    {hour_columns}
FROM public.driver_connection_times_totals dctt
INNER JOIN public.providers p ON p.id = dctt.provider_id
WHERE p.is_ecr = TRUE
  AND dctt.created_at_vzla::date BETWEEN DATE '{start_date}' AND DATE '{end_date}'
GROUP BY 1, 3
ORDER BY 1, 3;
""".strip()


# ─────────────────────────────────────────────────────────────
#  Fase 1 & 2 — Conteos y blend
# ─────────────────────────────────────────────────────────────

# Tipos alias para legibilidad
CountsKey  = tuple[int, int, str, int]   # (provider_id, weekday, bucket, hour)
DenomsKey  = tuple[int, int, str]        # (provider_id, weekday, bucket)
CountsDict = dict[CountsKey, float]
DenomsDict = dict[DenomsKey, float]


def build_counts(
    daily_rows: list[dict[str, str]],
    start_date: dt.date,
    end_date: dt.date,
) -> tuple[CountsDict, DenomsDict]:
    """Construye conteos crudos de conexión a partir de filas diarias.

    Parámetros
    ----------
    daily_rows : list[dict]
        Resultado de extract_daily_sql(): una fila por (conductor, día).
    start_date, end_date : dt.date
        Rango del que provienen las filas (para calcular denominadores).

    Devuelve
    --------
    counts : CountsDict
        Número de días en que cada (conductor, weekday, bucket, hora) tuvo conexión.
    denoms : DenomsDict
        Días elegibles por (conductor, weekday, bucket). Excluye fechas anteriores
        a la primera observación del conductor para no penalizar conductores nuevos.
    """
    # Mapa (conductor, fecha) → [hour_0, ..., hour_23]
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
    weight: float = RECENCY_WEIGHT,
) -> tuple[CountsDict, DenomsDict]:
    """Mezcla base histórica con observaciones recientes (pseudo-conteo).

    Fórmula de probabilidad resultante:
      P(driver, weekday, bucket, hour) =
          (hist_count  +  weight × recent_count)
        / (hist_denom  +  weight × recent_denom)

    Al multiplicar las observaciones recientes por `weight`, cada día
    reciente pesa como si fueran `weight` días históricos, dándoles más
    influencia sin descartar el historial largo.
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
) -> tuple[float, str]:
    """Devuelve (probabilidad, bucket_usado).

    Si el bucket primario tiene menos de MIN_BUCKET_DAYS días históricos,
    hace fallback al siguiente bucket más general.
    """
    bucket = ctx.bucket
    denom  = denoms.get((pid, ctx.weekday, bucket), 0)

    # Fallback si los datos del bucket primario son insuficientes
    if denom < MIN_BUCKET_DAYS:
        fallback = ctx.fallback_bucket
        if fallback is not None:
            fb_denom = denoms.get((pid, ctx.weekday, fallback), 0)
            if fb_denom >= MIN_BUCKET_DAYS:
                bucket = fallback
                denom  = fb_denom

    count = counts.get((pid, ctx.weekday, bucket, hour), 0)
    prob  = round(count / denom, 4) if denom > 0 else 0.0
    return prob, bucket


# ─────────────────────────────────────────────────────────────
#  Fase 3 — Proyección 5 días
# ─────────────────────────────────────────────────────────────

def generate_forecast(
    counts: CountsDict,
    denoms: DenomsDict,
    provider_ids: list[int],
    today: dt.date,
    n_days: int = FORECAST_DAYS,
) -> tuple[list[dict], list[dict]]:
    """Genera las filas de probabilidad para los próximos n_days días.

    Siempre incluye `today` como primer día.
    Si el pipeline se corre en días consecutivos, los días solapados se
    recalculan con los datos recientes más actualizados (blend ya incorporado).

    Devuelve
    --------
    raw_rows : list[dict]
        Una fila por (conductor, fecha, hora). ~5 × 748 × 24 = 89 760 filas.
    summary_rows : list[dict]
        Promedio de todos los conductores por (fecha, hora).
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
                prob, used_bucket = _lookup_prob(counts, denoms, pid, ctx, hour)

                raw_rows.append({
                    "provider_id":        pid,
                    "forecast_date":      fdate.isoformat(),
                    "weekday_num":        ctx.weekday,
                    "weekday_name":       WEEKDAY_NAMES[ctx.weekday],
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
                "weekday_name":               WEEKDAY_NAMES[ctx.weekday],
                "hour_of_day":                hour,
                **ctx.as_dict(),
                "avg_probability_connected":  f"{avg_prob:.4f}",
                "ecr_driver_count":           acc["count"],
                "expected_connected_drivers": f"{acc['sum_prob']:.2f}",
            })

    return raw_rows, summary_rows


# ─────────────────────────────────────────────────────────────
#  Ajustes por comportamiento reciente (sin ML)
#
#  Tres correcciones aplicadas DESPUÉS de generate_forecast():
#
#  1. Rolling blend  — mezcla 25 % de tasa reciente (14 d) con 75 % histórico,
#                      capturando momentum por hora sin depender del día-semana.
#  2. Antigüedad     — conductores con < 21 días de historial se mezclan con el
#                      promedio del grupo para suavizar estimaciones ruidosas.
#  3. Estado de actividad — multiplica la probabilidad por un factor de confianza
#                      según cuántos días se conectó en los últimos 14 días:
#                        activo (≥4 d): ×1.00  derivando (1-3 d): ×0.55  inactivo (0 d): ×0.15
# ─────────────────────────────────────────────────────────────

def _build_recent_map(
    hist_rows: list[dict],
    recent_rows: list[dict],
    today: dt.date,
    window: int,
) -> dict[tuple[int, dt.date], list[int]]:
    """(pid, date) → [hour_0..hour_23]  para los últimos `window` días."""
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
) -> dict[int, dict]:
    """Clasifica cada conductor según su actividad en los últimos 14 días.

    Devuelve dict[provider_id] → {state, confidence, days_active_14d}
    """
    window_map = _build_recent_map(hist_rows, recent_rows, today, ACTIVITY_WINDOW_DAYS)

    driver_active_days: dict[int, set[dt.date]] = defaultdict(set)
    for (pid, d), hours in window_map.items():
        if any(hours):
            driver_active_days[pid].add(d)

    all_pids = {int(r["provider_id"]) for r in hist_rows + recent_rows}
    result: dict[int, dict] = {}
    for pid in all_pids:
        n = len(driver_active_days.get(pid, set()))
        if n >= ACTIVITY_THRESHOLD_ACTIVE:
            state, conf = "activo", CONFIDENCE_ACTIVE
        elif n >= 1:
            state, conf = "derivando", CONFIDENCE_DRIFTING
        else:
            state, conf = "inactivo", CONFIDENCE_INACTIVE
        result[pid] = {"state": state, "confidence": conf, "days_active_14d": n}
    return result


def compute_rolling_rates(
    hist_rows: list[dict],
    recent_rows: list[dict],
    today: dt.date,
) -> dict[tuple[int, int], float]:
    """Tasa de conexión por (driver, hour) en los últimos ROLLING_WINDOW_DAYS días.

    Ignora día-semana deliberadamente: captura si el driver está activo en
    esa franja horaria recientemente, independientemente del día.
    """
    window_map = _build_recent_map(hist_rows, recent_rows, today, ROLLING_WINDOW_DAYS)
    window_floor = today - dt.timedelta(days=ROLLING_WINDOW_DAYS)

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
            ROLLING_WINDOW_DAYS,
            (today - max(first_obs, window_floor)).days,
        )
        if eligible_days <= 0:
            continue
        for hour in range(24):
            count = hour_counts.get((pid, hour), 0)
            rates[(pid, hour)] = count / eligible_days

    return rates


def compute_driver_tenure(
    hist_rows: list[dict],
    recent_rows: list[dict],
) -> dict[int, int]:
    """Días totales con al menos una hora de conexión por conductor."""
    days: dict[int, set[str]] = defaultdict(set)
    for row in hist_rows + recent_rows:
        pid = int(row["provider_id"])
        if any(int(row[f"hour_{h}"]) for h in range(24)):
            days[pid].add(row["observed_date"])
    return {pid: len(d) for pid, d in days.items()}


def apply_adjustments(
    raw_rows: list[dict],
    activity_states: dict[int, dict],
    rolling_rates: dict[tuple[int, int], float],
    driver_tenure: dict[int, int],
    days_since_last_connection: dict[int, int] | None = None,
) -> list[dict]:
    """Aplica los tres ajustes a cada fila de predicción.

    Orden de aplicación:
      1. Rolling blend  — corrige la probabilidad base con actividad reciente por hora
      2. Antigüedad     — suaviza conductores con poco historial hacia el promedio
      3. Confianza      — escala según estado de actividad en los últimos 14 días

    La probabilidad original se preserva en `probability_base` para auditoría.
    """
    # Promedio por (forecast_date, hour) sobre conductores activos → prior para nuevos
    group_sum: dict[tuple[str, int], float] = defaultdict(float)
    group_cnt: dict[tuple[str, int], int]   = defaultdict(int)
    for row in raw_rows:
        pid = int(row["provider_id"])
        if activity_states.get(pid, {}).get("state") == "activo":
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

        # 1 · Rolling blend
        p_roll = rolling_rates.get((pid, hour), 0.0)
        p_after_rolling = (1 - ROLLING_BLEND_WEIGHT) * p_base + ROLLING_BLEND_WEIGHT * p_roll

        # 2 · Antigüedad: blend hacia promedio de activos si poco historial
        tenure = driver_tenure.get(pid, 0)
        tenure_weight = min(1.0, tenure / TENURE_MIN_DAYS)
        p_grp = group_avg.get((fdate, hour), p_after_rolling)
        p_after_tenure = tenure_weight * p_after_rolling + (1 - tenure_weight) * p_grp

        # 3 · Confianza por estado de actividad
        act = activity_states.get(pid, {"state": "inactivo", "confidence": CONFIDENCE_INACTIVE, "days_active_14d": 0})
        activity_multiplier = act["confidence"]
        p_final = round(p_after_tenure * activity_multiplier, 4)

        new_row = dict(row)
        new_row["probability_base"]           = row["probability_connected"]
        new_row["rolling_rate_14d"]           = f"{p_roll:.4f}"
        new_row["probability_after_rolling"]  = f"{p_after_rolling:.4f}"
        new_row["group_prior_probability"]    = f"{p_grp:.4f}"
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
    """Recalcula las filas de resumen desde raw_rows ya ajustados."""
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


def extract_mongo_ids(
    hist_rows: list[dict],
    recent_rows: list[dict],
) -> dict[int, str]:
    """Extrae el mapa provider_id → mongo_id de las filas crudas.

    Usa recent_rows como fuente primaria (más fresco), con hist_rows como
    fallback para conductores que solo aparecen en el histórico.
    """
    result: dict[int, str] = {}
    for row in hist_rows + recent_rows:          # recent sobrescribe hist → OK
        pid = int(row["provider_id"])
        mid = row.get("mongo_id", "")
        if mid:
            result[pid] = mid
    return result


def compute_days_since_last_connection(
    hist_rows: list[dict],
    recent_rows: list[dict],
    today: dt.date,
) -> dict[int, int]:
    """Días transcurridos desde la última conexión de cada conductor.

    Busca la fecha más reciente con al menos una hora conectada.
    Si nunca conectó en el historial disponible, devuelve 999.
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


# ─────────────────────────────────────────────────────────────
#  Clasificación de turno (Diurno / Nocturno / Indeterminado)
# ─────────────────────────────────────────────────────────────
#
#  Día       : horas 6–18 (13 h)
#  5 bloques horarios — asignación por bloque dominante
#
#  Cada conductor se asigna al bloque donde tiene mayor probabilidad
#  promedio. Sin umbral mínimo por bloque → los Indeterminados caen
#  de ~70% a <1% (solo conductores con actividad total prácticamente nula).
#
#  Bloques (de ecr_config.SCHEDULE_BLOCKS):
#    Madrugada  0-5   Mañana  6-10   Mediodía 11-14
#    Tarde     15-19  Nocturno 20-23

from ecr_config import SCHEDULE_BLOCKS, SCHEDULE_INDET_THRESHOLD


def compute_driver_schedules(raw_rows: list[dict]) -> dict[str, str]:
    """Clasifica cada conductor en uno de los 5 bloques horarios.

    Lógica: se asigna al bloque con mayor probabilidad promedio.
    Solo 'Indeterminado' si el avg total del conductor < SCHEDULE_INDET_THRESHOLD.
    """
    # Acumular probabilidades por (conductor, hora)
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

        if total_avg < SCHEDULE_INDET_THRESHOLD:
            result[pid] = "Indeterminado"
            continue

        block_scores = {
            name: sum(h_avg.get(h, 0.0) for h in hours) / len(hours)
            for name, hours in SCHEDULE_BLOCKS.items()
        }
        result[pid] = max(block_scores, key=block_scores.get)

    return result


# ─────────────────────────────────────────────────────────────
#  Fase 4 — Escritura de salidas
# ─────────────────────────────────────────────────────────────

def write_csv_rows(path: Path, fieldnames: list[str], rows: list[dict]) -> None:
    with path.open("w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def build_js_data(
    raw_rows: list[dict],
    summary_rows: list[dict],
    hist_start: str,
    hist_end: str,
    recent_start: str,
    recent_end: str,
    today: dt.date,
    activity_states: dict[int, dict] | None = None,
    driver_tenure: dict[int, int] | None = None,
    days_since: dict[int, int] | None = None,
    driver_mongo_ids: dict[int, str] | None = None,
) -> str:
    """Serializa el payload completo para el HTML de visualización."""
    provider_ids     = sorted({int(r["provider_id"]) for r in raw_rows})
    forecast_dates   = sorted({r["forecast_date"] for r in raw_rows})
    driver_schedules = compute_driver_schedules(raw_rows)

    # driver_activity: {str(pid): {state, confidence, days_active_14d, tenure_days}}
    driver_activity: dict[str, dict] = {}
    for pid in provider_ids:
        act = (activity_states or {}).get(pid, {"state": "inactivo", "confidence": CONFIDENCE_INACTIVE, "days_active_14d": 0})
        driver_activity[str(pid)] = {
            "state":                    act["state"],
            "confidence":               act["confidence"],
            "days_active_14d":          act["days_active_14d"],
            "tenure_days":              (driver_tenure or {}).get(pid, 0),
            "days_since_last_connection": (days_since or {}).get(pid, 999),
        }

    # driver_mongo_ids: {str(pid): mongo_id}  — disponible en JS pero no mostrado en tabla
    driver_mongo_ids_str: dict[str, str] = {
        str(pid): (driver_mongo_ids or {}).get(pid, "")
        for pid in provider_ids
    }

    payload = {
        "meta": {
            "hist_window_start":     hist_start,
            "hist_window_end":       hist_end,
            "recent_window_start":   recent_start,
            "recent_window_end":     recent_end,
            "recency_weight":        RECENCY_WEIGHT,
            "forecast_window_start": forecast_dates[0] if forecast_dates else None,
            "forecast_window_end":   forecast_dates[-1] if forecast_dates else None,
            "forecast_days":         FORECAST_DAYS,
            "generated_on":          today.isoformat(),
            "driver_count":          len(provider_ids),
            "raw_row_count":         len(raw_rows),
            "summary_row_count":     len(summary_rows),
            "blend_formula": (
                f"P_base = (hist + {RECENCY_WEIGHT}×recent) / (hist_days + {RECENCY_WEIGHT}×recent_days). "
                f"P_adj = {1-ROLLING_BLEND_WEIGHT}×P_base + {ROLLING_BLEND_WEIGHT}×rolling_{ROLLING_WINDOW_DAYS}d. "
                f"Luego suavizado por antigüedad (<{TENURE_MIN_DAYS} días) y ×confianza_actividad."
            ),
            "activity_rule": (
                f"activo ≥{ACTIVITY_THRESHOLD_ACTIVE} días conectados en últimos {ACTIVITY_WINDOW_DAYS} d (×{CONFIDENCE_ACTIVE}). "
                f"derivando 1-{ACTIVITY_THRESHOLD_ACTIVE-1} días (×{CONFIDENCE_DRIFTING}). "
                f"inactivo 0 días (×{CONFIDENCE_INACTIVE})."
            ),
        },
        "summary":           summary_rows,
        "raw":               raw_rows,
        "provider_ids":      provider_ids,
        "driver_schedules":  driver_schedules,
        "driver_activity":   driver_activity,
        "driver_mongo_ids":  driver_mongo_ids_str,   # {str(provider_id): mongo_id}
    }
    return "window.ECR_DRIVER_WEEKLY_PROFILE = " + json.dumps(payload, ensure_ascii=True) + ";\n"


# ─────────────────────────────────────────────────────────────
#  main — orquestador
# ─────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(
        description="ECR Driver Weekly Profile — pipeline v2 con corrección reciente."
    )
    parser.add_argument(
        "--today",
        default=None,
        help="Fecha base (YYYY-MM-DD). Por defecto: fecha real del sistema.",
    )
    parser.add_argument(
        "--recency-weight",
        type=int,
        default=RECENCY_WEIGHT,
        help=f"Peso de cada día reciente vs histórico. Default: {RECENCY_WEIGHT}.",
    )
    parser.add_argument(
        "--import-push-log",
        metavar="JSON_FILE",
        default=None,
        help="Importa un JSON de pushes exportado desde el HTML al historial SQLite y sale.",
    )
    args = parser.parse_args()

    # ── Modo importación de pushes ────────────────────────────────
    if args.import_push_log:
        json_path = Path(args.import_push_log)
        if not json_path.exists():
            print(f"Error: archivo no encontrado: {json_path}")
            return
        init_history_db()
        n = import_push_log(json_path)
        print(f"✓ Importados {n} registros de push desde {json_path.name}")
        return

    today = dt.date.fromisoformat(args.today) if args.today else dt.date.today()
    recency_weight = args.recency_weight

    # ── Ventanas de fecha ────────────────────────────────────
    hist_start   = dt.date(today.year, 1, 1)
    hist_end     = today - dt.timedelta(days=RECENCY_WINDOW_DAYS + 1)
    recent_start = today - dt.timedelta(days=RECENCY_WINDOW_DAYS)
    recent_end   = today - dt.timedelta(days=1)                    # ayer (hoy puede ser parcial)

    no_hist_window = hist_end < hist_start

    print(f"[ECR Pipeline v2]  today={today}")
    if no_hist_window:
        print(f"  Histórico  : (vacío — modo sin historial, hist_end {hist_end} < hist_start {hist_start})")
    else:
        print(f"  Histórico  : {hist_start} → {hist_end}")
    print(f"  Reciente   : {recent_start} → {recent_end}")
    print(f"  Forecast   : {today} + {FORECAST_DAYS - 1} días")
    print(f"  Peso rec.  : {recency_weight}×")

    conn = parse_connect_file(CONNECT_FILE)

    # ── Fase 1: datos históricos (con caché) ─────────────────
    # El histórico sólo se consulta a Redshift UNA VEZ por día.
    # Las corridas 2ª y 3ª del mismo día cargan el caché (~1 s).
    hist_rows: list[dict[str, str]] = []
    if no_hist_window:
        print("\n[1/4] Ventana histórica vacía — omitiendo extracción")
    else:
        cached = load_hist_cache(hist_end)
        if cached is not None:
            hist_rows = cached
            print(f"\n[1/4] Histórico cargado desde caché  ({len(hist_rows):,} filas)")
        else:
            print("\n[1/4] Extrayendo histórico desde Redshift...")
            hist_rows = run_psql_rows(
                extract_daily_sql(hist_start.isoformat(), hist_end.isoformat()), conn
            )
            save_hist_cache(hist_end, hist_rows)
            print(f"      {len(hist_rows):,} filas guardadas en caché")

    # ── Fase 2: datos recientes + blend ──────────────────────
    print("[2/4] Extrayendo datos recientes y mezclando...")
    recent_rows = run_psql_rows(
        extract_daily_sql(recent_start.isoformat(), recent_end.isoformat()), conn
    )
    print(f"      {len(recent_rows):,} filas recientes")

    hist_counts,   hist_denoms   = build_counts(hist_rows,   hist_start,   hist_end)
    recent_counts, recent_denoms = build_counts(recent_rows, recent_start, recent_end)
    counts, denoms = blend_counts(
        hist_counts, hist_denoms, recent_counts, recent_denoms, weight=recency_weight
    )

    all_provider_ids = sorted(
        {int(r["provider_id"]) for r in hist_rows}
        | {int(r["provider_id"]) for r in recent_rows}
    )
    print(f"      {len(all_provider_ids):,} conductores ECR activos")

    # ── Fase 3: proyección ────────────────────────────────────
    print("[3/4] Generando proyección 5 días...")
    raw_rows, _ = generate_forecast(counts, denoms, all_provider_ids, today)

    # ── Fase 3.5: ajustes por comportamiento reciente ─────────
    print("      Calculando estado de actividad y rolling rates...")
    activity_states = compute_activity_states(hist_rows, recent_rows, today)
    rolling_rates   = compute_rolling_rates(hist_rows, recent_rows, today)
    driver_tenure   = compute_driver_tenure(hist_rows, recent_rows)

    state_counts = {"activo": 0, "derivando": 0, "inactivo": 0}
    for v in activity_states.values():
        state_counts[v["state"]] += 1
    print(f"      🟢 activos={state_counts['activo']}  🟡 derivando={state_counts['derivando']}  🔴 inactivos={state_counts['inactivo']}")

    days_since      = compute_days_since_last_connection(hist_rows, recent_rows, today)
    mongo_ids       = extract_mongo_ids(hist_rows, recent_rows)
    raw_rows        = apply_adjustments(
        raw_rows, activity_states, rolling_rates, driver_tenure,
        days_since_last_connection=days_since,
    )
    summary_rows = recompute_summary(raw_rows)

    print(f"      Muestra ajustada:")
    for row in summary_rows[:5]:
        print(
            f"        {row['forecast_date']} {row['weekday_name']:9s} "
            f"avg_prob={row['avg_probability_connected']}"
        )

    # ── Fase 4: salida ────────────────────────────────────────
    print("[4/4] Escribiendo archivos...")
    forecast_start = today.isoformat()
    forecast_end   = (today + dt.timedelta(days=FORECAST_DAYS - 1)).isoformat()
    slug = f"{forecast_start}_to_{forecast_end}"

    raw_csv     = WORKSPACE / f"ecr_driver_forecast_raw_{slug}.csv"
    summary_csv = WORKSPACE / f"ecr_driver_forecast_summary_{slug}.csv"
    js_file     = WEB_DIR   / "ecr_driver_weekly_profile_data.js"

    raw_fieldnames = [
        "provider_id", "forecast_date", "weekday_num", "weekday_name",
        "hour_of_day", "is_post_quincena", "is_holiday", "is_banking_holiday",
        "context_bucket", "used_bucket",
        "probability_connected", "probability_base",
        "rolling_rate_14d", "probability_after_rolling",
        "group_prior_probability", "tenure_weight", "probability_after_tenure",
        "activity_multiplier", "days_since_last_connection",
        "activity_state", "activity_confidence", "days_active_14d", "driver_tenure_days",
    ]
    summary_fieldnames = [
        "forecast_date", "weekday_num", "weekday_name", "hour_of_day",
        "is_post_quincena", "is_holiday", "is_banking_holiday", "context_bucket",
        "avg_probability_connected", "ecr_driver_count", "expected_connected_drivers",
    ]

    write_csv_rows(raw_csv,     raw_fieldnames,     raw_rows)
    write_csv_rows(summary_csv, summary_fieldnames, summary_rows)

    js_content = build_js_data(
        raw_rows, summary_rows,
        hist_start.isoformat(), hist_end.isoformat(),
        recent_start.isoformat(), recent_end.isoformat(),
        today,
        activity_states=activity_states,
        driver_tenure=driver_tenure,
        days_since=days_since,
        driver_mongo_ids=mongo_ids,
    )
    js_file.write_text(js_content)

    print(f"\n  ✓ {raw_csv.name}  ({len(raw_rows):,} filas)")
    print(f"  ✓ {summary_csv.name}  ({len(summary_rows):,} filas)")
    print(f"  ✓ {js_file}")

    # ── Historial de predicciones ─────────────────────────────
    init_history_db()
    save_to_history(
        run_meta={
            "run_date":             today.isoformat(),
            "hist_start":           hist_start.isoformat(),
            "hist_end":             hist_end.isoformat(),
            "recent_start":         recent_start.isoformat(),
            "recent_end":           recent_end.isoformat(),
            "recency_weight":       recency_weight,
            "driver_count":         len(all_provider_ids),
            "forecast_window_start": forecast_start,
            "forecast_window_end":   forecast_end,
        },
        raw_rows=raw_rows,
    )


if __name__ == "__main__":
    main()
