#!/usr/bin/env python3
"""
002_seed_calendar.py — Populate dim_calendar table.

Generates pre-computed day context classifications for 2025-2032
using the domain layer's classify_date() function.

Usage (inside Docker):
    python backend/db/002_seed_calendar.py
Or via psql from the output:
    python backend/db/002_seed_calendar.py | psql $DATABASE_URL
"""
import sys
import os
import datetime as dt

# Add backend to path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from domain.models.day_context import classify_date

import psycopg2

DATABASE_URL = os.environ.get("DATABASE_URL_SYNC") or os.environ.get("DATABASE_URL", "").replace("+asyncpg", "")

def seed_calendar(conn):
    start = dt.date(2025, 1, 1)
    end   = dt.date(2032, 12, 31)
    rows = []
    current = start
    while current <= end:
        ctx = classify_date(current)
        rows.append((
            current,
            ctx.weekday,
            ["Sunday","Monday","Tuesday","Wednesday","Thursday","Friday","Saturday"][ctx.weekday],
            ctx.bucket,
            ctx.is_holiday,
            ctx.is_banking_holiday,
            ctx.is_post_quincena,
        ))
        current += dt.timedelta(days=1)

    with conn.cursor() as cur:
        cur.executemany("""
            INSERT INTO dim_calendar
                (date, weekday_num, weekday_name, context_bucket,
                 is_holiday, is_banking_holiday, is_post_quincena)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (date) DO UPDATE SET
                weekday_num        = EXCLUDED.weekday_num,
                weekday_name       = EXCLUDED.weekday_name,
                context_bucket     = EXCLUDED.context_bucket,
                is_holiday         = EXCLUDED.is_holiday,
                is_banking_holiday = EXCLUDED.is_banking_holiday,
                is_post_quincena   = EXCLUDED.is_post_quincena
        """, rows)
        conn.commit()
    print(f"  Seeded {len(rows)} calendar rows (2025-01-01 to 2032-12-31)")


if __name__ == "__main__":
    url = DATABASE_URL
    if "+asyncpg" in url:
        url = url.replace("postgresql+asyncpg://", "postgresql://")
    conn = psycopg2.connect(url)
    seed_calendar(conn)
    conn.close()
    print("Calendar seed complete.")
