"""
prediction.py — Pydantic response schemas for the prediction API endpoints.
"""

from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, Field, field_validator


class HourPrediction(BaseModel):
    """Hourly probability for a single driver."""
    hour: int
    probability_base: float
    probability_connected: float
    probability_rain_adjusted: Optional[float] = None
    probability_live_adjusted: Optional[float] = None


class DriverPrediction(BaseModel):
    """All hourly predictions for a single driver on a single date."""
    provider_id: int
    mongo_id: str
    is_ecr: bool = True
    city: str = ""
    rain_sensitivity: Optional[float] = None
    has_car_assigned: bool = False
    activity_status: str   # active | drifting | inactive
    shift_block: str       # Dawn | Morning | Midday | Afternoon | Night | Undetermined
    hours: list[HourPrediction]


class PredictionsResponse(BaseModel):
    """Full driver-level predictions response for a given forecast date."""
    forecast_date: str
    context_bucket: str
    drivers: list[DriverPrediction]


class SummaryHour(BaseModel):
    """Fleet-level statistics for a single hour on a given forecast date."""
    hour: int
    avg_probability: float
    expected_connected_drivers: float
    driver_count: int


class SummaryResponse(BaseModel):
    """Fleet-wide summary response for a given forecast date."""
    forecast_date: str
    context_bucket: str
    hours: list[SummaryHour]


class ForecastDatesResponse(BaseModel):
    """Forecast window dates from the latest pipeline run."""
    forecast_dates: list[str]
    window_start: str | None = None
    window_end: str | None = None


class DriverListItem(BaseModel):
    """Minimal driver record for the driver list endpoint."""
    provider_id: int
    mongo_id: str
    city: str = ""
    rain_sensitivity: Optional[float] = None
    has_car_assigned: bool = False
    activity_status: str
    shift_block: str


class PushRequest(BaseModel):
    """Request body for the push notification proxy endpoint."""
    external_user_ids: list[str] = Field(..., min_length=1)
    title: str = Field(..., min_length=1, max_length=50)
    body: str = Field(..., min_length=1, max_length=240)
    target_date: str | None = None
    target_hour: int | None = None

    @field_validator("title", "body", mode="before")
    @classmethod
    def strip_non_empty(cls, value: str) -> str:
        if not isinstance(value, str):
            return value
        stripped = value.strip()
        if not stripped:
            raise ValueError("must not be empty")
        return stripped


class PushResponse(BaseModel):
    """Response from the push notification proxy endpoint."""
    sent: int
    braze_status: int
    message: str = ""


# ── Live Tracking Schemas ─────────────────────────────────────

class LiveDriverLocation(BaseModel):
    provider_id: int
    mongo_id: Optional[str] = None
    lat: Optional[float] = None
    lng: Optional[float] = None
    is_active: Optional[int] = None
    is_approved: Optional[int] = None
    is_available: Optional[int] = None
    is_trip: Optional[list] = None
    location_updated_time: Optional[datetime] = None
    last_event_at: Optional[datetime] = None
    is_stale: Optional[bool] = None

class LiveDriversResponse(BaseModel):
    timestamp: datetime
    active_count: int
    approved_count: int
    available_count: int
    stale_count: int
    drivers: List[LiveDriverLocation]

class StateChangeItem(BaseModel):
    id: int
    changed_at: datetime
    cluster_time: Optional[datetime] = None
    field_name: str
    new_value: Optional[int] = None
    operation_type: Optional[str] = None

class DriverStateHistoryResponse(BaseModel):
    provider_id: int
    total_changes: int
    changes: List[StateChangeItem]


class HourlyActualHour(BaseModel):
    """Tracker-backed connection actuals for one Caracas hour."""
    hour: int
    connected_count: int
    provider_ids: list[int]
    was_connected_provider_ids: list[int]


class HourlyConnectionActualsResponse(BaseModel):
    """Fleet-wide hourly connection actuals from driver_connections (tracker)."""
    date: str
    hours: list[HourlyActualHour]
