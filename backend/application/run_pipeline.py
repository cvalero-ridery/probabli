"""
run_pipeline.py — Main pipeline runner for the ECR driver connectivity predictions.

Orchestrates the 4-phase ECR prediction pipeline by wiring together the
domain services and infrastructure adapters.

Usage (inside Docker or virtualenv):
    python -m application.run_pipeline
    python -m application.run_pipeline --force-refresh   # skip cache, re-query Redshift
    python -m application.run_pipeline --today 2026-06-01  # override the reference date
    python -m application.run_pipeline --import-push-log pushes.json  # import push log

Phases:
    1. Historical base     — full-year Redshift data (cached once per day)
    2. Recency correction  — last N days weighted N× vs historical
    3. 5-day forecast      — probability per (driver, date, hour) + adjustments
    4. Export              — CSV raw, CSV summary, JS data blob, SQLite history
    5. PostgreSQL sync     — dim_drivers (mongo_id), predictions_current
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path


def run_pipeline(
    force_refresh: bool = False,
    today: dt.date | None = None,
    recency_weight: int | None = None,
) -> None:
    """Execute the full 4-phase ECR prediction pipeline.

    Parameters
    ----------
    force_refresh : bool
        If True, skip the pickle cache and re-query Redshift for historical data.
        Useful when the SQL or data format has changed.
    today : dt.date | None
        Override the reference date. Defaults to the system date.
    recency_weight : int | None
        Override the recency weight parameter. Defaults to PipelineParams default.
    """
    from infrastructure.config.settings import get_settings
    from infrastructure.config.pipeline_params import DEFAULT_PARAMS
    from infrastructure.database.redshift_adapter import RedshiftAdapter
    from infrastructure.database.sqlite_adapter import SQLiteAdapter
    from infrastructure.cache.pickle_cache import PickleCache
    from domain.services.prediction_engine import (
        build_counts,
        blend_counts,
        generate_forecast,
        compute_activity_states,
        compute_rolling_rates,
        compute_driver_tenure,
        compute_days_since_last_connection,
        extract_mongo_ids,
        extract_driver_metadata,
        apply_adjustments,
        recompute_summary,
        compute_rain_sensitivity,
    )
    from application.export_service import ExportService

    settings = get_settings()
    params   = DEFAULT_PARAMS

    if today is None:
        today = dt.date.today()
    if recency_weight is None:
        recency_weight = params.recency_weight

    # ── Date windows ────────────────────────────────────────────
    hist_start   = dt.date(today.year, 1, 1)
    hist_end     = today - dt.timedelta(days=params.recency_window_days + 1)
    recent_start = today - dt.timedelta(days=params.recency_window_days)
    recent_end   = today - dt.timedelta(days=1)   # yesterday (today may be partial)

    no_hist_window = hist_end < hist_start

    print(f"[ECR Pipeline v2]  today={today}")
    if no_hist_window:
        print(f"  Historical : (empty — no-history mode, hist_end {hist_end} < hist_start {hist_start})")
    else:
        print(f"  Historical : {hist_start} -> {hist_end}")
    print(f"  Recent     : {recent_start} -> {recent_end}")
    print(f"  Forecast   : {today} + {params.forecast_days - 1} days")
    print(f"  Rec. weight: {recency_weight}x")

    # ── Infrastructure setup ─────────────────────────────────────
    repo    = RedshiftAdapter(settings)
    store   = SQLiteAdapter(settings.db_path)
    cache   = PickleCache(settings.cache_dir)
    exporter = ExportService(settings.data_dir)

    store.init_schema()

    # ── Phase 1: historical data (with daily cache) ──────────────
    # Historical data is queried from Redshift only once per calendar day.
    # Subsequent runs on the same day load from the gzip+pickle cache (~1 s).
    hist_rows: list[dict] = []
    if no_hist_window:
        print("\n[1/4] Historical window empty — skipping Redshift extraction")
    elif not force_refresh:
        hist_rows = cache.load(hist_end) or []
    else:
        hist_rows = []

    if no_hist_window:
        pass
    elif hist_rows:
        print(f"\n[1/4] Historical data loaded from cache  ({len(hist_rows):,} rows)")
    else:
        print("\n[1/4] Extracting historical data from Redshift...")
        hist_rows = repo.fetch_daily_rows(hist_start, hist_end)
        cache.save(hist_end, hist_rows)
        print(f"      {len(hist_rows):,} rows saved to cache")

    # ── Phase 2: recent data + Bayesian blend ────────────────────
    print("[2/4] Extracting recent data and blending...")
    recent_rows = repo.fetch_daily_rows(recent_start, recent_end)
    print(f"      {len(recent_rows):,} recent rows")

    hist_counts,   hist_denoms   = build_counts(hist_rows,   hist_start,   hist_end)
    recent_counts, recent_denoms = build_counts(recent_rows, recent_start, recent_end)
    counts, denoms = blend_counts(
        hist_counts, hist_denoms,
        recent_counts, recent_denoms,
        weight=recency_weight,
    )

    all_provider_ids = sorted(
        {int(r["provider_id"]) for r in hist_rows}
        | {int(r["provider_id"]) for r in recent_rows}
    )
    print(f"      {len(all_provider_ids):,} ECR drivers")

    # ── Phase 3: 5-day forecast ───────────────────────────────────
    print("[3/4] Generating 5-day forecast...")
    raw_rows, _ = generate_forecast(
        counts=counts,
        denoms=denoms,
        provider_ids=all_provider_ids,
        today=today,
        n_days=params.forecast_days,
        weekday_names=params.weekday_names,
        min_bucket_days=params.min_bucket_days,
    )

    # ── Phase 3.5: behavioral adjustments ────────────────────────
    print("      Computing activity states and rolling rates...")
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

    state_counts = {"active": 0, "drifting": 0, "inactive": 0}
    for v in activity_states.values():
        state_counts[v["state"]] = state_counts.get(v["state"], 0) + 1
    print(
        f"      active={state_counts['active']}"
        f"  drifting={state_counts['drifting']}"
        f"  inactive={state_counts['inactive']}"
    )

    days_since = compute_days_since_last_connection(hist_rows, recent_rows, today)
    mongo_ids, is_ecr_flags, cities = extract_driver_metadata(hist_rows, recent_rows)
    with_mongo = sum(1 for mid in mongo_ids.values() if mid)
    with_city  = sum(1 for c in cities.values() if c)
    print(f"      mongo_ids: {with_mongo:,} / {len(all_provider_ids):,} drivers")
    print(f"      city: {with_city:,} / {len(all_provider_ids):,} drivers")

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
    summary_rows = recompute_summary(raw_rows)

    for row in raw_rows:
        pid = int(row["provider_id"])
        row["mongo_id"] = mongo_ids.get(pid, "")
        row["city"]     = cities.get(pid, "")

    # ── Rain sensitivity (Caracas drivers only) ───────────────────
    caracas_driver_ids = {pid for pid, city in cities.items() if city == "caracas"}
    rain_sensitivities: dict[int, dict] = {}

    if caracas_driver_ids:
        print(f"      Caracas drivers: {len(caracas_driver_ids):,}")
        try:
            from infrastructure.database.postgresql_adapter import fetch_caracas_hourly_rain_sync
            rain_map = fetch_caracas_hourly_rain_sync(
                hist_start, recent_end, rain_mm_threshold=params.rain_mm_threshold
            )
            print(f"      Climate slots: {len(rain_map):,} (Caracas citywide)")

            rain_sensitivities = compute_rain_sensitivity(
                hist_rows=hist_rows,
                recent_rows=recent_rows,
                rain_map=rain_map,
                caracas_driver_ids=caracas_driver_ids,
                min_rain_samples=params.min_rain_samples,
            )
            valid = sum(1 for v in rain_sensitivities.values() if v.get("sensitivity") is not None)
            print(f"      rain_sensitivity: {valid:,} valid / {len(rain_sensitivities):,} Caracas drivers")
        except Exception as exc:
            print(f"  [WARN] Rain sensitivity skipped: {exc}")
    else:
        print("      No Caracas drivers found — skipping rain sensitivity")

    print("      Sample (adjusted):")
    for row in summary_rows[:5]:
        print(
            f"        {row['forecast_date']} {row['weekday_name']:9s} "
            f"avg_prob={row['avg_probability_connected']}"
        )

    # ── Phase 4: export outputs ───────────────────────────────────
    print("[4/4] Writing output files...")
    forecast_start = today.isoformat()
    forecast_end   = (today + dt.timedelta(days=params.forecast_days - 1)).isoformat()

    raw_path     = exporter.write_raw_csv(raw_rows, today, params.forecast_days)
    summary_path = exporter.write_summary_csv(summary_rows, today, params.forecast_days)

    meta = {
        "hist_window_start":   hist_start.isoformat(),
        "hist_window_end":     hist_end.isoformat(),
        "recent_window_start": recent_start.isoformat(),
        "recent_window_end":   recent_end.isoformat(),
        "recency_weight":      recency_weight,
        "forecast_days":       params.forecast_days,
        "blend_formula": (
            f"P_base = (hist + {recency_weight}x_recent) / (hist_days + {recency_weight}x_recent_days). "
            f"P_adj = {1 - params.rolling_blend_weight}xP_base + "
            f"{params.rolling_blend_weight}x_rolling_{params.rolling_window_days}d. "
            f"Then tenure smoothing (< {params.tenure_min_days} days) "
            f"and x_activity_confidence."
        ),
        "activity_rule": (
            f"active >= {params.activity_threshold_active} days connected "
            f"in last {params.activity_window_days} d (x{params.confidence_active}). "
            f"drifting 1-{params.activity_threshold_active - 1} days "
            f"(x{params.confidence_drifting}). "
            f"inactive 0 days (x{params.confidence_inactive})."
        ),
    }

    js_path = exporter.write_js_blob(
        raw_rows=raw_rows,
        summary_rows=summary_rows,
        meta=meta,
        today=today,
        schedule_blocks=params.schedule_blocks,
        schedule_indet_threshold=params.schedule_indet_threshold,
        activity_states=activity_states,
        driver_tenure=driver_tenure,
        days_since=days_since,
        driver_mongo_ids=mongo_ids,
        confidence_inactive=params.confidence_inactive,
        driver_cities=cities,
        rain_sensitivities=rain_sensitivities if rain_sensitivities else None,
    )

    print(f"\n  [OK] {raw_path.name}  ({len(raw_rows):,} rows)")
    print(f"  [OK] {summary_path.name}  ({len(summary_rows):,} rows)")
    print(f"  [OK] {js_path}")

    # ── Persist run to SQLite history ─────────────────────────────
    run_meta = {
        "run_date":              today.isoformat(),
        "hist_start":            hist_start.isoformat(),
        "hist_end":              hist_end.isoformat(),
        "recent_start":          recent_start.isoformat(),
        "recent_end":            recent_end.isoformat(),
        "recency_weight":        recency_weight,
        "driver_count":          len(all_provider_ids),
        "forecast_window_start": forecast_start,
        "forecast_window_end":   forecast_end,
    }
    store.save_run(run_meta=run_meta, raw_rows=raw_rows)

    # ── Phase 5: PostgreSQL sync ──────────────────────────────────
    print("[5/5] Syncing to PostgreSQL...")
    try:
        from application.sync_postgres import sync_pipeline_outputs
        sync_pipeline_outputs(
            raw_rows=raw_rows,
            mongo_ids=mongo_ids,
            is_ecr_flags=is_ecr_flags,
            provider_ids=all_provider_ids,
            today=today,
            run_meta=run_meta,
            cities=cities,
            rain_sensitivities=rain_sensitivities if rain_sensitivities else None,
        )
        print("  [OK] PostgreSQL sync complete")
        try:
            from infrastructure.database.postgresql_adapter import recompute_rain_adjusted_sync
            adjusted = recompute_rain_adjusted_sync(
                min_mm=params.rain_effect_min_mm,
                full_mm=params.rain_effect_full_mm,
            )
            print(f"  [OK] Rain-adjusted predictions updated ({adjusted:,} rows)")
        except Exception as exc:
            print(f"  [WARN] Rain-adjusted recompute failed: {exc}")
        try:
            from application.adjust_predictions_live import adjust_predictions_live
            live_adjusted = adjust_predictions_live()
            print(f"  [OK] Live-adjusted predictions updated ({live_adjusted:,} rows)")
        except Exception as exc:
            print(f"  [WARN] Live-adjusted recompute failed: {exc}")
    except Exception as exc:
        print(f"  [WARN] PostgreSQL sync failed: {exc}")
        print("         Run: python -m application.sync_postgres --mongo-ids-only")


def import_push_log(json_path: Path) -> None:
    """Import a browser-exported push log JSON into the SQLite history database.

    Parameters
    ----------
    json_path : Path
        Path to the JSON file exported from the HTML dashboard.
    """
    from infrastructure.config.settings import get_settings
    from infrastructure.database.sqlite_adapter import SQLiteAdapter

    if not json_path.exists():
        print(f"Error: file not found: {json_path}")
        sys.exit(1)

    settings = get_settings()
    store    = SQLiteAdapter(settings.db_path)
    store.init_schema()

    records = json.loads(json_path.read_text(encoding="utf-8"))
    n = store.import_push_log(records)
    print(f"[OK] Imported {n} push notification records from {json_path.name}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="ECR Driver Weekly Profile — prediction pipeline v2"
    )
    parser.add_argument(
        "--today",
        default=None,
        help="Reference date (YYYY-MM-DD). Defaults to system date.",
    )
    parser.add_argument(
        "--force-refresh",
        action="store_true",
        help="Skip the pickle cache and re-query Redshift for historical data.",
    )
    parser.add_argument(
        "--recency-weight",
        type=int,
        default=None,
        help="Weight of each recent day vs historical. Overrides DEFAULT_PARAMS.",
    )
    parser.add_argument(
        "--import-push-log",
        metavar="JSON_FILE",
        default=None,
        help="Import a browser-exported push log JSON and exit.",
    )
    args = parser.parse_args()

    if args.import_push_log:
        import_push_log(Path(args.import_push_log))
    else:
        today_override = dt.date.fromisoformat(args.today) if args.today else None
        run_pipeline(
            force_refresh=args.force_refresh,
            today=today_override,
            recency_weight=args.recency_weight,
        )
