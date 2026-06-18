"""
adjust_predictions_live.py — Recompute probability_live_adjusted every 15 minutes.

Uses tracker data (driver_location_current, driver_connections) to nudge today's
hourly predictions based on whether each driver is connected now, how long they
have been connected today, and their typical shift length from the profile.

Usage:
    python -m application.adjust_predictions_live
"""

from __future__ import annotations

import argparse
import sys

from infrastructure.database.postgresql_adapter import recompute_live_adjusted_sync


def adjust_predictions_live() -> int:
    """Run live connection adjustment and refresh fleet summary."""
    updated = recompute_live_adjusted_sync()
    print(f"[live-adjust] updated {updated:,} prediction rows")
    return updated


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Recompute probability_live_adjusted from real connection state"
    )
    args = parser.parse_args()
    try:
        adjust_predictions_live()
    except Exception as exc:
        print(f"[live-adjust] FATAL: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
