#!/usr/bin/env bash
# init_pg.sh — Apply PostgreSQL schema migrations (idempotent).
# Safe to run on every startup; fixes DBs created before newer tables/views existed.

set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

if [[ ! -f .env ]]; then
  echo "[init_pg] Missing .env"
  exit 1
fi

set -a
# shellcheck disable=SC1091
source .env
set +a

PG_USER="${POSTGRES_USER:-prob_connect}"
PG_DB="${POSTGRES_DB:-prob_connect}"

if ! docker compose ps postgres 2>/dev/null | grep -q "Up"; then
  echo "[init_pg] PostgreSQL container is not running."
  exit 1
fi

echo "[init_pg] Applying PostgreSQL schema..."
docker compose exec -T postgres psql \
  -v ON_ERROR_STOP=1 \
  -U "$PG_USER" \
  -d "$PG_DB" \
  < backend/db/001_schema.sql

if [[ -f backend/db/005_climate_historical.sql ]]; then
  echo "[init_pg] Applying 005_climate_historical.sql..."
  docker compose exec -T postgres psql \
    -v ON_ERROR_STOP=1 \
    -U "$PG_USER" \
    -d "$PG_DB" \
    < backend/db/005_climate_historical.sql
fi

if [[ -f backend/db/006_driver_city.sql ]]; then
  echo "[init_pg] Applying 006_driver_city.sql..."
  docker compose exec -T postgres psql \
    -v ON_ERROR_STOP=1 \
    -U "$PG_USER" \
    -d "$PG_DB" \
    < backend/db/006_driver_city.sql
fi

if [[ -f backend/db/007_climate_forecast.sql ]]; then
  echo "[init_pg] Applying 007_climate_forecast.sql..."
  docker compose exec -T postgres psql \
    -v ON_ERROR_STOP=1 \
    -U "$PG_USER" \
    -d "$PG_DB" \
    < backend/db/007_climate_forecast.sql
fi

if [[ -f backend/db/008_live_adjusted.sql ]]; then
  echo "[init_pg] Applying 008_live_adjusted.sql..."
  docker compose exec -T postgres psql \
    -v ON_ERROR_STOP=1 \
    -U "$PG_USER" \
    -d "$PG_DB" \
    < backend/db/008_live_adjusted.sql
fi

if [[ -f backend/db/009_is_trip.sql ]]; then
  echo "[init_pg] Applying 009_is_trip.sql..."
  docker compose exec -T postgres psql \
    -v ON_ERROR_STOP=1 \
    -U "$PG_USER" \
    -d "$PG_DB" \
    < backend/db/009_is_trip.sql
fi

if [[ -f backend/db/010_redshift_connections.sql ]]; then
  echo "[init_pg] Applying 010_redshift_connections.sql..."
  docker compose exec -T postgres psql \
    -v ON_ERROR_STOP=1 \
    -U "$PG_USER" \
    -d "$PG_DB" \
    < backend/db/010_redshift_connections.sql
fi

if [[ -f backend/db/011_car_rentals_status.sql ]]; then
  echo "[init_pg] Applying 011_car_rentals_status.sql..."
  docker compose exec -T postgres psql \
    -v ON_ERROR_STOP=1 \
    -U "$PG_USER" \
    -d "$PG_DB" \
    < backend/db/011_car_rentals_status.sql
fi

echo "[init_pg] PostgreSQL schema up to date."
