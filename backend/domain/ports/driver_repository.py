"""
driver_repository.py — Port (abstract interface) for raw driver connection data.

Implementations live in infrastructure/database/. This module defines
ONLY the contract — no I/O, no imports from infrastructure.
"""

from abc import ABC, abstractmethod
import datetime as dt


class DriverRepository(ABC):
    """Port: provides raw daily connection data from the data warehouse.

    Each row represents one driver on one calendar date, with 24 binary
    flags indicating whether the driver was connected during each hour.
    """

    @abstractmethod
    def fetch_daily_rows(self, start_date: dt.date, end_date: dt.date) -> list[dict]:
        """Return one row per (driver, date) with 24 binary hour connection flags.

        Parameters
        ----------
        start_date : dt.date
            Start of the date range (inclusive).
        end_date : dt.date
            End of the date range (inclusive).

        Returns
        -------
        list[dict]
            Each dict contains:
            - provider_id  (str) — internal numeric driver ID
            - mongo_id     (str) — Braze external user ID
            - observed_date (str) — ISO date string
            - hour_0 … hour_23 (str) — '1' if connected that hour, '0' otherwise
        """
        ...
