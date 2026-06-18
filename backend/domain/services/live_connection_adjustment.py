"""
live_connection_adjustment.py — Real-time connection state adjustment for today's forecast.

Adjusts hourly probabilities using live tracker data (driver_location_current,
driver_connections). Recalculated every 15 minutes; only affects today's remaining
hours (current hour through 23).

Adjustment intuition
--------------------
- Connected now → higher probability of staying connected in the current hour
  and near-term profile hours (momentum).
- Connected many hours vs preferred shift length → fatigue: lower probability
  the driver remains connected (e.g. 8h worker with 8h already connected).
- Disconnected after a partial shift → reduced probability of reconnecting today.
- Disconnected, never connected today, peak hour passing → late-start penalty.
"""

from __future__ import annotations

from dataclasses import dataclass


def clamp01(value: float) -> float:
    return max(0.0, min(1.0, value))


@dataclass(frozen=True)
class LiveAdjustmentParams:
    """Tuning knobs for live connection adjustment."""

    peak_hour_threshold: float = 0.20
    """Min base probability to count an hour as part of the driver's typical shift."""

    connected_now_blend: float = 0.82
    """Weight toward high persistence when driver is connected in the current hour."""

    momentum_weight: float = 0.35
    """Max fractional boost for upcoming profile hours while shift is in progress."""

    fatigue_penalty_max: float = 0.75
    """Max fractional reduction when shift length is exceeded while still connected."""

    partial_shift_decay: float = 0.60
    """Multiplier when disconnected after connecting earlier today."""

    late_start_penalty: float = 0.45
    """Max fractional reduction in current peak hour when not yet connected."""


@dataclass(frozen=True)
class LiveDriverState:
    """Snapshot of a driver's real connection state at adjustment time."""

    provider_id: int
    is_connected_now: bool
    hours_connected_today: int
    current_hour: int
    minute_of_hour: int


@dataclass(frozen=True)
class DriverTodayProfile:
    """Today's hourly base probabilities for one driver."""

    hour_probs: dict[int, float]

    @property
    def preferred_daily_hours(self) -> float:
        active = [p for p in self.hour_probs.values() if p >= 0.20]
        if active:
            return float(len([h for h, p in self.hour_probs.items() if p >= 0.20]))
        avg = sum(self.hour_probs.values()) / 24
        return max(4.0, min(12.0, avg * 24))


def compute_hours_connected_today(
    connected_hours: set[int],
    *,
    is_connected_now: bool,
    current_hour: int,
) -> int:
    """Count distinct hours connected today, including the live current hour."""
    hours = set(connected_hours)
    if is_connected_now:
        hours.add(current_hour)
    return len(hours)


def adjust_hour_probability(
    base_prob: float,
    target_hour: int,
    state: LiveDriverState,
    profile: DriverTodayProfile,
    params: LiveAdjustmentParams | None = None,
) -> float:
    """Return live-adjusted probability for one (driver, today, hour) slot."""
    p = clamp01(base_prob)
    cfg = params or LiveAdjustmentParams()
    ch = state.current_hour

    if target_hour < ch:
        return p

    preferred = max(profile.preferred_daily_hours, 1.0)
    fatigue_ratio = state.hours_connected_today / preferred
    peak_prob = profile.hour_probs.get(target_hour, 0.0)
    is_peak_hour = peak_prob >= cfg.peak_hour_threshold

    if target_hour == ch:
        if state.is_connected_now:
            quarter_bonus = 1.0 + (1.0 - state.minute_of_hour / 60.0) * 0.05
            target = clamp01(0.92 * quarter_bonus)
            p = p * (1.0 - cfg.connected_now_blend) + cfg.connected_now_blend * target
        elif is_peak_hour and base_prob >= cfg.peak_hour_threshold:
            lateness = state.minute_of_hour / 60.0
            p *= max(1.0 - cfg.late_start_penalty, 1.0 - lateness * cfg.late_start_penalty)

    elif target_hour > ch:
        if state.is_connected_now:
            if fatigue_ratio < 1.0 and is_peak_hour:
                momentum = cfg.momentum_weight * (1.0 - fatigue_ratio)
                p = clamp01(p * (1.0 + momentum))
            elif fatigue_ratio >= 1.0:
                overshoot = min(fatigue_ratio - 1.0 + 0.5, 2.0)
                penalty = cfg.fatigue_penalty_max * overshoot / 2.0
                if target_hour == ch + 1:
                    p *= max(0.08, 1.0 - penalty)
                else:
                    p *= max(0.05, 1.0 - penalty * 1.2)
        elif state.hours_connected_today > 0:
            if is_peak_hour:
                p *= cfg.partial_shift_decay
            else:
                p *= cfg.partial_shift_decay * 0.85

    return clamp01(round(p, 4))


def adjust_driver_today(
    hour_probs: dict[int, float],
    state: LiveDriverState,
    params: LiveAdjustmentParams | None = None,
) -> dict[int, float]:
    """Adjust all hours for one driver on today."""
    profile = DriverTodayProfile(hour_probs=hour_probs)
    return {
        hour: adjust_hour_probability(
            hour_probs.get(hour, 0.0),
            hour,
            state,
            profile,
            params,
        )
        for hour in range(24)
    }
