"""
open_meteo_client.py — Fetch hourly rain data from Open-Meteo.

Uses the Historical Forecast API (no API key). Coordinates come from
dim_climate_hexagons.latitude_api / longitude_api.
"""

from __future__ import annotations

import datetime as dt
import time
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

import httpx

from infrastructure.config.timezone import CARACAS_TZ

if TYPE_CHECKING:
    pass

DEFAULT_BASE_URL = "https://historical-forecast-api.open-meteo.com/v1/forecast"
FORECAST_BASE_URL = "https://api.open-meteo.com/v1/forecast"
HOURLY_VARS = "rain,precipitation,precipitation_probability"


class OpenMeteoClient:
    """HTTP client for Open-Meteo hourly climate data."""

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = 30.0,
        request_delay_seconds: float = 0.2,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._request_delay = request_delay_seconds

    def fetch_hourly_for_date(
        self,
        latitude: float,
        longitude: float,
        target_date: dt.date,
    ) -> list[dict]:
        """Return 24 hourly observations for a Caracas calendar day.

        Each dict has keys:
            observed_at_utc (datetime UTC-aware)
            rain, precipitation, precipitation_probability (float | None, prob 0–1)
        """
        params = {
            "latitude": latitude,
            "longitude": longitude,
            "start_date": target_date.isoformat(),
            "end_date": target_date.isoformat(),
            "hourly": HOURLY_VARS,
            "timezone": "America/Caracas",
        }

        with httpx.Client(timeout=self._timeout) as client:
            response = client.get(self._base_url, params=params)
            response.raise_for_status()
            payload = response.json()

        hourly = payload.get("hourly") or {}
        times = hourly.get("time") or []
        rains = hourly.get("rain") or []
        precs = hourly.get("precipitation") or []
        probs = hourly.get("precipitation_probability") or []

        if len(times) != 24:
            raise ValueError(
                f"Expected 24 hourly rows for {target_date}, got {len(times)} "
                f"at ({latitude}, {longitude})"
            )

        records: list[dict] = []
        for i, time_str in enumerate(times):
            local_dt = dt.datetime.fromisoformat(time_str).replace(tzinfo=CARACAS_TZ)
            records.append({
                "observed_at_utc": local_dt.astimezone(dt.timezone.utc),
                "rain": _as_float(rains[i]),
                "precipitation": _as_float(precs[i]),
                "precipitation_probability": _parse_probability(probs[i]),
            })

        if self._request_delay > 0:
            time.sleep(self._request_delay)

        return records

    def fetch_forecast(
        self,
        latitude: float,
        longitude: float,
        forecast_days: int = 7,
    ) -> list[dict]:
        """Return forward-looking hourly forecast rows (UTC timestamps).

        Uses Open-Meteo /v1/forecast which includes precipitation_probability
        (the archive API returns null for probability).

        Each dict has keys:
            observed_at_utc, rain, precipitation, precipitation_probability
        """
        params = {
            "latitude": latitude,
            "longitude": longitude,
            "hourly": HOURLY_VARS,
            "forecast_days": forecast_days,
            "timezone": "America/Caracas",
        }

        with httpx.Client(timeout=self._timeout) as client:
            response = client.get(FORECAST_BASE_URL, params=params)
            response.raise_for_status()
            payload = response.json()

        hourly = payload.get("hourly") or {}
        times = hourly.get("time") or []
        rains = hourly.get("rain") or []
        precs = hourly.get("precipitation") or []
        probs = hourly.get("precipitation_probability") or []

        now_caracas = dt.datetime.now(tz=CARACAS_TZ)
        current_hour_caracas = now_caracas.replace(minute=0, second=0, microsecond=0)
        records: list[dict] = []
        for i, time_str in enumerate(times):
            local_dt = dt.datetime.fromisoformat(time_str).replace(tzinfo=CARACAS_TZ)
            # Keep the current Caracas hour and all later hours.
            if local_dt < current_hour_caracas:
                continue
            records.append({
                "observed_at_utc": local_dt.astimezone(dt.timezone.utc),
                "rain": _as_float(rains[i]),
                "precipitation": _as_float(precs[i]),
                "precipitation_probability": _parse_probability(probs[i]),
            })

        if self._request_delay > 0:
            time.sleep(self._request_delay)

        return records


def _as_float(value: object) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _parse_probability(value: object) -> float | None:
    prob = _as_float(value)
    if prob is None:
        return None
    return prob / 100.0 if prob > 1.0 else prob
