"""
redshift_adapter.py — Concrete implementation of DriverRepository for Amazon Redshift.

Reads raw driver connection data from Redshift using psycopg2. Returns one row
per (driver, date) with 24 binary hour flags indicating connection presence.

The SQL query aggregates from the ``driver_connection_times_totals`` table,
joining with ``providers`` to filter ECR drivers only.
"""

from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

try:
    import psycopg2
    import psycopg2.extras
    _PSYCOPG2_AVAILABLE = True
except ImportError:
    _PSYCOPG2_AVAILABLE = False

from domain.ports.driver_repository import DriverRepository

if TYPE_CHECKING:
    from infrastructure.config.settings import Settings


class RedshiftAdapter(DriverRepository):
    """Implements DriverRepository by querying Amazon Redshift via psycopg2.

    Parameters
    ----------
    settings : Settings
        Application settings providing Redshift connection credentials.
        Credentials are never hardcoded — always loaded from environment.

    Examples
    --------
    >>> from infrastructure.config.settings import get_settings
    >>> adapter = RedshiftAdapter(get_settings())
    >>> rows = adapter.fetch_daily_rows(dt.date(2026, 1, 1), dt.date(2026, 6, 15))
    """

    def __init__(self, settings: "Settings") -> None:
        self._settings = settings

    def fetch_daily_rows(self, start_date: dt.date, end_date: dt.date) -> list[dict]:
        """Execute the extraction SQL and return rows as dicts.

        Each returned dict has string values (for compatibility with the rest
        of the pipeline). Numeric hour flags are '0' or '1' strings.

        Parameters
        ----------
        start_date : dt.date
            Start of the date range (inclusive).
        end_date : dt.date
            End of the date range (inclusive).

        Returns
        -------
        list[dict]
            One dict per (driver, date) with keys:
            provider_id, mongo_id, observed_date, hour_0 … hour_23.

        Raises
        ------
        RuntimeError
            If psycopg2 is not installed.
        psycopg2.Error
            On any database connection or query error.
        """
        if not _PSYCOPG2_AVAILABLE:
            raise RuntimeError(
                "psycopg2 is not installed. Run: pip install psycopg2-binary"
            )
        sql = self._extract_daily_sql(start_date.isoformat(), end_date.isoformat())
        with self._get_connection() as conn:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(sql)
                rows = cur.fetchall()
        # Convert RealDict → plain dict with string values (pipeline compatibility)
        return [
            {k: str(v) if v is not None else "" for k, v in row.items()}
            for row in rows
        ]

    def _get_connection(self):
        """Create and return a psycopg2 connection to Redshift.

        Connection timeout is 30 seconds. Statement timeout is 5 minutes,
        preventing runaway queries from blocking the pipeline indefinitely.
        """
        s = self._settings
        return psycopg2.connect(
            host=s.redshift_host,
            port=s.redshift_port,
            dbname=s.redshift_db,
            user=s.redshift_user,
            password=s.redshift_password,
            connect_timeout=30,
            options="-c statement_timeout=300000",   # 5-minute query limit
        )

    @staticmethod
    def _extract_daily_sql(start_date: str, end_date: str) -> str:
        """Build the SQL query for daily driver connection extraction.

        Returns one row per (ECR driver, calendar date) with 24 binary columns
        indicating whether the driver was connected during each hour of the day.

        MAX(CASE ...) aggregation handles multiple connection events in the same
        hour — we only care whether the driver was present, not how many times.

        Parameters
        ----------
        start_date : str
            ISO date string for the start of the range (e.g. '2026-01-01').
        end_date : str
            ISO date string for the end of the range (e.g. '2026-06-15').
        """
        hour_columns = ",\n        ".join(
            f"MAX(CASE WHEN COALESCE(dctt.hour_{h}, 0) > 0 THEN 1 ELSE 0 END) AS hour_{h}"
            for h in range(24)
        )
        return f"""
SELECT
    dctt.provider_id,
    MAX(p.mongo_id) AS mongo_id,
    MAX(CASE WHEN p.is_ecr THEN 1 ELSE 0 END) AS is_ecr,
    MAX(LOWER(COALESCE(p.city, ''))) AS city,
    dctt.created_at_vzla::date AS observed_date,
    {hour_columns}
FROM public.driver_connection_times_totals dctt
INNER JOIN public.providers p ON p.id = dctt.provider_id
WHERE p.is_ecr = TRUE
  AND dctt.created_at_vzla::date BETWEEN DATE '{start_date}' AND DATE '{end_date}'
GROUP BY dctt.provider_id, dctt.created_at_vzla::date
ORDER BY dctt.provider_id, dctt.created_at_vzla::date;
""".strip()
