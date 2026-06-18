#!/usr/bin/env bash
# dev.sh — Beta environment: Postgres + Tracker in Docker; Backend + Vite locally.
#
#   PostgreSQL  → Docker (port 5433)
#   Tracker     → Docker (MongoDB Change Stream → PostgreSQL)
#   Backend     → uvicorn with --reload (port 8000)
#   Frontend    → Vite dev server (port 5173)
#
# Press Ctrl+C to stop backend and frontend. Docker services keep running.
# Stop Docker: make down

set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

# Backend deps (psycopg2, asyncpg, pydantic) require Python 3.11 — same as Docker.
find_python() {
  for candidate in python3.11 python3.12; do
    if command -v "$candidate" >/dev/null 2>&1; then
      echo "$candidate"
      return 0
    fi
  done
  return 1
}

ensure_venv() {
  local python_bin
  python_bin="$(find_python)" || {
    echo "[beta] Python 3.11 is required for local backend (matches Docker image)."
    echo "[beta] Install it: brew install python@3.11"
    exit 1
  }

  local need_create=0
  if [[ ! -d venv ]]; then
    need_create=1
  elif ! venv/bin/python -c 'import sys; raise SystemExit(0 if sys.version_info[:2] == (3, 11) else 1)' 2>/dev/null; then
    echo "[beta] Removing incompatible venv ($(venv/bin/python --version 2>/dev/null || echo unknown))..."
    rm -rf venv
    need_create=1
  fi

  if [[ "$need_create" -eq 1 ]]; then
    echo "[beta] Creating Python virtualenv ($("$python_bin" --version))..."
    "$python_bin" -m venv venv
  fi
}

echo "[beta] prob-connect — starting from zero …"

if [[ ! -f .env ]]; then
  if [[ -f .env.example ]]; then
    echo "[beta] No .env found — copying from .env.example"
    cp .env.example .env
    echo "[beta] Edit .env with your credentials, then run: make start ENV=beta"
    exit 1
  fi
  echo "[beta] Missing .env — run: cp .env.example .env"
  exit 1
fi

if ! command -v docker >/dev/null 2>&1; then
  echo "[beta] Docker is required but not installed."
  exit 1
fi

if ! docker info >/dev/null 2>&1; then
  echo "[beta] Docker daemon is not running."
  exit 1
fi

set -a
# shellcheck disable=SC1091
source .env
set +a

export DATA_DIR="$ROOT/data"
export CACHE_DIR="$ROOT/data/cache"
export DB_PATH="$ROOT/data/db/predictions_history.db"
export DATABASE_URL="${DATABASE_URL//@postgres:5432/@localhost:5433}"
export DATABASE_URL="${DATABASE_URL//@postgres:/@localhost:5433/}"

mkdir -p data/raw data/cache data/db data/pgdata tracker/data

echo "[beta] Stopping Docker backend/frontend/scheduler (if running)..."
docker compose stop backend frontend scheduler >/dev/null 2>&1 || true

echo "[beta] Starting PostgreSQL + Tracker..."
docker compose up -d postgres tracker

echo "[beta] Waiting for PostgreSQL..."
for _ in $(seq 1 60); do
  if docker compose exec -T postgres pg_isready -U "${POSTGRES_USER:-prob_connect}" -d "${POSTGRES_DB:-prob_connect}" >/dev/null 2>&1; then
    break
  fi
  sleep 1
done

if ! docker compose exec -T postgres pg_isready -U "${POSTGRES_USER:-prob_connect}" -d "${POSTGRES_DB:-prob_connect}" >/dev/null 2>&1; then
  echo "[beta] PostgreSQL did not become ready in time."
  exit 1
fi

echo "[beta] PostgreSQL ready on localhost:5433"

bash scripts/init_pg.sh

ensure_venv

echo "[beta] Installing backend dependencies..."
venv/bin/pip install -q --upgrade pip
venv/bin/pip install -q -r backend/requirements.txt

echo "[beta] Installing frontend dependencies..."
npm --prefix frontend install

free_dev_port() {
  local port=$1
  local pids
  pids=$(lsof -ti tcp:"$port" -sTCP:LISTEN 2>/dev/null || true)
  [[ -z "$pids" ]] && return 0

  for pid in $pids; do
    local args
    args=$(ps -p "$pid" -o args= 2>/dev/null || true)
    if [[ "$args" == *"uvicorn"* ]] || [[ "$args" == *"vite"* ]]; then
      echo "[beta] Stopping stale prob-connect process on port $port (PID $pid)..."
      kill "$pid" 2>/dev/null || true
      sleep 1
    else
      echo "[beta] Port $port is already in use (PID $pid)."
      echo "[beta]         $args"
      echo "[beta] Stop that process and retry, or run: lsof -ti tcp:$port -sTCP:LISTEN | xargs kill"
      exit 1
    fi
  done

  if lsof -ti tcp:"$port" -sTCP:LISTEN >/dev/null 2>&1; then
    echo "[beta] Port $port is still in use after cleanup."
    exit 1
  fi
}

for port in 8000 5173; do
  free_dev_port "$port"
done

BACKEND_PID=""
FRONTEND_PID=""

cleanup() {
  echo ""
  echo "[beta] Stopping backend and frontend..."
  [[ -n "$BACKEND_PID" ]] && kill "$BACKEND_PID" 2>/dev/null || true
  [[ -n "$FRONTEND_PID" ]] && kill "$FRONTEND_PID" 2>/dev/null || true
  wait "$BACKEND_PID" "$FRONTEND_PID" 2>/dev/null || true
  echo "[beta] Stopped. Docker services still running (make down to stop all)."
}

trap cleanup EXIT INT TERM

echo "[beta] Starting backend (uvicorn --reload)..."
(
  cd backend
  exec "$ROOT/venv/bin/uvicorn" api.main:app --host 0.0.0.0 --port 8000 --reload
) &
BACKEND_PID=$!

echo "[beta] Starting frontend (Vite on port 5173)..."
(
  cd frontend
  exec npm run dev -- --host 0.0.0.0 --port 5173
) &
FRONTEND_PID=$!

echo ""
echo "  ┌─────────────────────────────────────────────────────┐"
echo "  │  prob-connect — beta (local dev)                    │"
echo "  ├─────────────────────────────────────────────────────┤"
echo "  │  Frontend  → http://localhost:5173                  │"
echo "  │  Backend   → http://localhost:8000                  │"
echo "  │  API docs  → http://localhost:8000/docs               │"
echo "  │  Postgres  → localhost:5433                         │"
echo "  │  Tracker   → running in Docker                      │"
echo "  ├─────────────────────────────────────────────────────┤"
echo "  │  Pipeline: make pipeline (requires make prod first) │"
echo "  │  Stop:     Ctrl+C (local) / make down (all Docker)  │"
echo "  └─────────────────────────────────────────────────────┘"
echo ""
echo "  Press Ctrl+C to stop backend and frontend."
echo ""

wait "$BACKEND_PID" "$FRONTEND_PID"
