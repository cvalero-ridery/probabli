#!/usr/bin/env bash
# prod.sh — Production environment: all 5 services via Docker Compose.

set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

echo "[prod] prob-connect — starting from zero …"

if [[ ! -f .env ]]; then
  if [[ -f .env.example ]]; then
    echo "[prod] No .env found — copying from .env.example"
    cp .env.example .env
    echo "[prod] Edit .env with your credentials, then run: make start ENV=prod"
    exit 1
  fi
  echo "[prod] Missing .env — run: cp .env.example .env"
  exit 1
fi

if ! command -v docker >/dev/null 2>&1; then
  echo "[prod] Docker is required but not installed."
  exit 1
fi

if ! docker info >/dev/null 2>&1; then
  echo "[prod] Docker daemon is not running."
  exit 1
fi

mkdir -p data/raw data/cache data/db data/pgdata tracker/data

echo "[prod] Building and starting all services..."
docker compose up -d --build

echo "[prod] Waiting for services to become healthy..."
docker compose up -d --wait 2>/dev/null || true

echo "[prod] Applying PostgreSQL schema..."
bash scripts/init_pg.sh

if docker compose ps backend 2>/dev/null | grep -q "Up"; then
  echo "[prod] Initializing SQLite database (if needed)..."
  bash scripts/init_db.sh 2>/dev/null || true
fi

echo ""
echo "  ┌─────────────────────────────────────────────────────┐"
echo "  │  prob-connect — production (Docker)                 │"
echo "  ├─────────────────────────────────────────────────────┤"
echo "  │  Frontend  → http://localhost:5173                  │"
echo "  │  Backend   → http://localhost:8000                  │"
echo "  │  API docs  → http://localhost:8000/docs               │"
echo "  │  Postgres  → localhost:5433                         │"
echo "  ├─────────────────────────────────────────────────────┤"
  echo "  │  Services: backend, frontend, scheduler, climate-sync,"
  echo "  │            tracker, postgres                        │"
echo "  ├─────────────────────────────────────────────────────┤"
echo "  │  First run: make pipeline                           │"
echo "  │  Logs:      make logs                               │"
echo "  │  Stop:       make down                              │"
echo "  └─────────────────────────────────────────────────────┘"
echo ""
