"""
connection_history.py — Shared inference logic for the tracker (mirrors backend module).
"""
from __future__ import annotations

import datetime as dt
from typing import Any, Literal

ConnectionStatus = Literal["yes", "no", "no_data"]

SOURCE_RANK = {
    "change_stream": 1,
    "hourly_snapshot": 2,
    "reconciliation": 3,
    "bootstrap_snapshot": 4,
    "inferred": 5,
}


def resolve_connection_status(*, was_connected: bool, has_data: bool) -> ConnectionStatus:
    if not has_data:
        return "no_data"
    return "yes" if was_connected else "no"


def completed_max_hour(is_today: bool, current_hour: int | None) -> int:
    if is_today and current_hour is not None:
        return max(current_hour - 1, -1)
    return 23


def filter_observable_rows(
    rows: list[dict[str, Any]],
    *,
    is_today: bool,
    current_hour: int | None,
) -> list[dict[str, Any]]:
    if not is_today or current_hour is None:
        return rows
    max_hour = completed_max_hour(is_today, current_hour)
    return [r for r in rows if int(r["hour_of_day"]) <= max_hour]


def _pick_row(hour_rows: list[dict[str, Any]]) -> dict[str, Any]:
    return sorted(
        hour_rows,
        key=lambda r: (
            SOURCE_RANK.get(r.get("source", ""), 99),
            r.get("recorded_at") or dt.datetime.min.replace(tzinfo=dt.timezone.utc),
        ),
    )[0]


def build_hourly_connection_detail_map(
    rows: list[dict[str, Any]],
) -> dict[int, dict[str, Any]]:
    by_hour: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        hour = int(row["hour_of_day"])
        by_hour.setdefault(hour, []).append(row)

    result: dict[int, dict[str, Any]] = {}
    for hour, hour_rows in by_hour.items():
        was_connected = any(r["connected"] for r in hour_rows)
        pick = _pick_row(hour_rows)
        result[hour] = {
            "connected": was_connected,
            "wasConnected": was_connected,
            "status": resolve_connection_status(was_connected=was_connected, has_data=True),
            "inferred": pick.get("source") == "inferred",
        }
    return result


def _last_hour_before(details: dict[int, dict[str, Any]], hour: int) -> int | None:
    prior = [h for h in details if h < hour]
    return max(prior) if prior else None


def _first_hour_after(
    details: dict[int, dict[str, Any]],
    hour: int,
    *,
    max_hour: int = 23,
) -> int | None:
    later = [h for h in details if hour < h <= max_hour]
    return min(later) if later else None


def _set_inferred(details: dict[int, dict[str, Any]], hour: int, *, connected: bool) -> None:
    was_connected = connected
    details[hour] = {
        "connected": was_connected,
        "wasConnected": was_connected,
        "status": resolve_connection_status(was_connected=was_connected, has_data=True),
        "inferred": True,
    }


def infer_connection_gaps(
    details: dict[int, dict[str, Any]],
    *,
    current_hour: int | None = None,
    is_today: bool = False,
    live_connected: bool | None = None,
) -> None:
    max_hour = completed_max_hour(is_today, current_hour)

    for hour in range(max_hour + 1):
        if hour in details:
            continue

        prev_hour = _last_hour_before(details, hour)
        next_hour = _first_hour_after(details, hour, max_hour=max_hour)
        if prev_hour is None:
            continue

        prev = details[prev_hour]
        nxt = details[next_hour] if next_hour is not None else None

        if prev.get("status") == "yes" and nxt is not None and nxt.get("status") == "yes":
            _set_inferred(details, hour, connected=True)
        elif prev.get("status") == "no" and nxt is not None and nxt.get("status") == "no":
            _set_inferred(details, hour, connected=False)
        elif (
            prev.get("status") == "yes"
            and nxt is None
            and is_today
            and current_hour is not None
            and hour < current_hour
            and live_connected is True
        ):
            _set_inferred(details, hour, connected=True)

    if is_today and current_hour is not None:
        for h in list(details):
            if h > max_hour:
                del details[h]


def compute_inferred_rows_for_driver(
    rows: list[dict[str, Any]],
    *,
    provider_id: int,
    target_date: dt.date,
    is_today: bool,
    current_hour: int,
    live_connected: bool | None,
) -> list[dict[str, Any]]:
    observable = filter_observable_rows(
        rows, is_today=is_today, current_hour=current_hour
    )
    details = build_hourly_connection_detail_map(observable)
    infer_connection_gaps(
        details,
        current_hour=current_hour,
        is_today=is_today,
        live_connected=live_connected,
    )

    existing_hours = {int(r["hour_of_day"]) for r in observable}
    inferred: list[dict[str, Any]] = []
    max_hour = completed_max_hour(is_today, current_hour)
    for hour, detail in details.items():
        if hour > max_hour:
            continue
        if not detail.get("inferred") or hour in existing_hours:
            continue
        inferred.append(
            {
                "provider_id": provider_id,
                "connection_date": target_date,
                "hour_of_day": hour,
                "connected": detail["status"] == "yes",
            }
        )
    return inferred
