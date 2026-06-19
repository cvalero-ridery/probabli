# ─────────────────────────────────────────────────────────────
#  prob-connect — Makefile
#  All commands run via Docker. Requires: docker, docker compose.
#
#  Quick start:
#    cp .env.example .env   # fill in credentials
#    make start ENV=beta    # local dev (Vite on :5173)
#    make start ENV=prod    # full Docker stack
# ─────────────────────────────────────────────────────────────

.PHONY: help build up down restart logs logs-backend logs-frontend logs-scheduler logs-climate-sync \
        pipeline pipeline-force climate-sync climate-forecast connections-redshift shell-backend shell-frontend init-pg \
        backup-db clean-cache clean-pyc update status start dev prod dev-down

# Default target
help:
	@echo ""
	@echo "  prob-connect — available commands"
	@echo ""
	@echo "  Quick start (0 → 100)"
	@echo "    make start ENV=beta    Beta: Postgres+Tracker in Docker, backend+Vite local"
	@echo "    make start ENV=prod    Prod: all 5 services in Docker"
	@echo "    make start             Same as ENV=beta"
	@echo ""
	@echo "  Setup"
	@echo "    make build             Build all Docker images"
	@echo ""
	@echo "  Environments (aliases)"
	@echo "    make dev               Alias for make start ENV=beta"
	@echo "    make prod              Alias for make start ENV=prod"
	@echo "    make dev-down          Stop PostgreSQL + Tracker containers"
	@echo ""
	@echo "  Operation"
	@echo "    make up                Start all services (background)"
	@echo "    make down              Stop all services"
	@echo "    make restart           Restart all services"
	@echo "    make status            Show container status"
	@echo ""
	@echo "  Logs"
	@echo "    make logs              Tail all logs"
	@echo "    make logs-backend      Backend logs only"
	@echo "    make logs-frontend     Frontend logs only"
	@echo "    make logs-scheduler    Scheduler logs only"
	@echo "    make logs-climate-sync Climate sync logs only"
	@echo ""
	@echo "  Pipeline"
	@echo "    make pipeline          Run prediction pipeline now"
	@echo "    make pipeline-force    Run pipeline, skip cache"
	@echo "    make climate-sync      Sync yesterday rain for all H3 hexagons"
	@echo "    make climate-forecast  Sync 7-day rain forecast + rain-adjusted predictions"
	@echo "    make connections-redshift  Sync last 72h driver connections from Redshift"
	@echo "    make live-adjust       Recompute live connection-adjusted predictions (today)"
	@echo ""
	@echo "  Dev"
	@echo "    make shell-backend     Bash into backend container"
	@echo "    make shell-frontend    Bash into frontend container"
	@echo ""
	@echo "  Maintenance"
	@echo "    make init-pg           Apply PostgreSQL schema migrations"
	@echo "    make backup-db         Copy SQLite DB to data/db/backups/"
	@echo "    make clean-cache       Delete old cache files from data/cache/"
	@echo "    make update            git pull + rebuild + restart"
	@echo ""

# ── Unified start (0 → 100) ───────────────────────────────
start:
	@bash scripts/start.sh "$(or $(ENV),beta)"

# ── Environment aliases ────────────────────────────────────
dev:
	@bash scripts/start.sh beta

prod:
	@bash scripts/start.sh prod

dev-down:
	docker compose stop postgres tracker

# ── Setup ──────────────────────────────────────────────────
build:
	docker compose build --no-cache

# ── Operation ──────────────────────────────────────────────
up:
	docker compose up -d
	@echo "  Backend  → http://localhost:8000"
	@echo "  Frontend → http://localhost:5173"
	@echo "  API docs → http://localhost:8000/docs"

down:
	docker compose down

restart:
	docker compose restart

status:
	docker compose ps

# ── Logs ───────────────────────────────────────────────────
logs:
	docker compose logs -f

logs-backend:
	docker compose logs -f backend

logs-frontend:
	docker compose logs -f frontend

logs-scheduler:
	docker compose logs -f scheduler

# ── Pipeline ───────────────────────────────────────────────
pipeline:
	docker compose exec backend python -m application.run_pipeline
	@echo "Pipeline complete. CSV files saved to data/raw/"

pipeline-force:
	docker compose exec backend python -m application.run_pipeline --force-refresh

live-adjust:
	docker compose exec backend python -m application.adjust_predictions_live
	@echo "Live-adjusted predictions updated."

sync-mongo-ids:
	docker compose exec backend python -m application.sync_postgres --mongo-ids-only
	@echo "mongo_id backfill complete."

climate-sync:
	docker compose exec backend python -m application.sync_climate_daily
	@echo "Climate sync complete."

climate-forecast:
	docker compose exec backend python -m application.sync_climate_forecast
	@echo "Climate forecast sync complete."

connections-redshift:
	docker compose exec backend python -m application.sync_connections_redshift
	@echo "Redshift connections sync complete."

logs-climate-sync:
	docker compose logs -f climate-sync

# ── Dev shells ─────────────────────────────────────────────
shell-backend:
	docker compose exec backend bash

shell-frontend:
	docker compose exec frontend sh

# ── Maintenance ────────────────────────────────────────────
init-pg:
	@bash scripts/init_pg.sh

backup-db:
	@mkdir -p data/db/backups
	@cp data/db/predictions_history.db data/db/backups/predictions_history_$$(date +%Y%m%d_%H%M%S).db
	@echo "Backup saved to data/db/backups/"

clean-cache:
	@find data/cache -name "*.pkl.gz" -mtime +1 -delete
	@echo "Old cache files deleted."

clean-pyc:
	@find . -name "__pycache__" -type d -exec rm -rf {} + 2>/dev/null || true
	@find . -name "*.pyc" -delete 2>/dev/null || true
	@echo "Python cache cleared."

update:
	git pull
	docker compose build --no-cache
	docker compose up -d
	@echo "Update complete."
