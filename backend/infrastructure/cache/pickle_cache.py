"""
pickle_cache.py — Gzip-compressed pickle cache for Redshift historical data.

The historical data extraction (full year from Redshift) takes ~60 seconds.
This cache saves the result for the calendar day, so that the 2nd and 3rd
pipeline runs on the same day load in ~1 second instead of re-querying.

Cache files are named: hist_{YYYY-MM-DD}_{VERSION}.pkl.gz
Old cache files from previous days are automatically deleted on save.

CACHE_VERSION should be bumped whenever the SQL schema or row format changes,
to prevent stale cached data from being loaded with the new code.
"""

from __future__ import annotations

import datetime as dt
import gzip
import pickle
from pathlib import Path

CACHE_VERSION = "v3"   # Bumped from v2 due to hexagonal architecture refactor


class PickleCache:
    """Manages a single-file gzip+pickle cache for Redshift row data.

    One cache file is kept per calendar day. On save, all cache files
    from other days are automatically cleaned up to prevent accumulation.

    Parameters
    ----------
    cache_dir : Path
        Directory where cache files are stored. Must exist.

    Examples
    --------
    >>> cache = PickleCache(Path("/app/data/cache"))
    >>> rows = cache.load(dt.date.today())  # None if no cache
    >>> if rows is None:
    ...     rows = fetch_from_redshift(...)
    ...     cache.save(dt.date.today(), rows)
    """

    def __init__(self, cache_dir: Path) -> None:
        self._cache_dir = cache_dir
        self._cache_dir.mkdir(parents=True, exist_ok=True)

    def load(self, hist_end: dt.date) -> list[dict] | None:
        """Load cached rows for the given hist_end date.

        Parameters
        ----------
        hist_end : dt.date
            The end date of the historical extraction (used as the cache key).

        Returns
        -------
        list[dict] or None
            The cached rows if a valid cache file exists, otherwise None.
        """
        path = self._cache_path(hist_end)
        if path.exists():
            with gzip.open(path, "rb") as f:
                return pickle.load(f)
        return None

    def save(self, hist_end: dt.date, rows: list[dict]) -> None:
        """Save rows to cache and clean up old cache files.

        After saving, any cache files from other days (different hist_end)
        are deleted. Only one cache file is kept at any time.

        Parameters
        ----------
        hist_end : dt.date
            The end date of the historical extraction (cache key).
        rows : list[dict]
            The raw Redshift rows to cache.
        """
        path = self._cache_path(hist_end)
        with gzip.open(path, "wb") as f:
            pickle.dump(rows, f, protocol=pickle.HIGHEST_PROTOCOL)

        # Remove cache files from other days to avoid accumulation
        for old_file in self._cache_dir.glob("hist_*.pkl.gz"):
            if old_file != path:
                old_file.unlink(missing_ok=True)

    def _cache_path(self, hist_end: dt.date) -> Path:
        """Return the full path for the cache file for a given hist_end date."""
        return self._cache_dir / f"hist_{hist_end.isoformat()}_{CACHE_VERSION}.pkl.gz"
