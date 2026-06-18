"""
climate.py — Pydantic schemas for climate forecast endpoints.
"""

from typing import Optional

from pydantic import BaseModel


class ClimateForecastHour(BaseModel):
    """Citywide rain stats for one Caracas hour."""
    hour: int
    avg_rain_probability: Optional[float] = None
    max_rain_probability: Optional[float] = None
    avg_rain_mm: Optional[float] = None


class ClimateForecastSummaryResponse(BaseModel):
    """Per-hour citywide rain summary for a forecast date."""
    date: str
    hours: list[ClimateForecastHour]


class ClimateHexagonCell(BaseModel):
    """Rain data for one H3 hexagon at a specific hour."""
    h3_index: str
    lat: float
    lng: float
    rain_probability: Optional[float] = None
    rain_mm: Optional[float] = None


class ClimateHexagonsResponse(BaseModel):
    """Per-hexagon rain map data for one Caracas hour."""
    date: str
    hour: int
    cells: list[ClimateHexagonCell]


class ClimateForecastDatesResponse(BaseModel):
    """Future Caracas dates available in climate_forecast."""
    dates: list[str]
