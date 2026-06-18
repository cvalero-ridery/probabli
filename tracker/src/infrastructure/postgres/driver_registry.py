"""Load known drivers from PostgreSQL dim_drivers."""

from __future__ import annotations

from typing import Dict, Set, Tuple

import psycopg2


def load_known_drivers(database_url: str) -> Tuple[Set[int], Dict[str, int]]:
    """Return (provider_ids, mongo_id → provider_id)."""
    conn = psycopg2.connect(database_url)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT provider_id, mongo_id FROM dim_drivers")
            rows = cur.fetchall()
    finally:
        conn.close()

    provider_ids = {int(row[0]) for row in rows}
    mongo_to_provider = {str(row[1]): int(row[0]) for row in rows if row[1]}
    return provider_ids, mongo_to_provider
