#!/usr/bin/env bash
# start.sh — Single entry point to boot prob-connect from zero.
#
# Usage:
#   make start              # beta (local dev)
#   make start ENV=beta     # same as above
#   make start ENV=prod     # full Docker stack
#
# Beta:  Postgres + Tracker in Docker; Backend + Vite locally (port 5173)
# Prod:  All 5 services in Docker (frontend on port 5173)

set -euo pipefail

ENV="${1:-beta}"
ENV="$(echo "$ENV" | tr '[:upper:]' '[:lower:]')"

case "$ENV" in
  beta|dev)
    exec bash "$(dirname "$0")/dev.sh"
    ;;
  prod|production)
    exec bash "$(dirname "$0")/prod.sh"
    ;;
  *)
    echo "[start] Unknown ENV: $ENV"
    echo "[start] Use: make start ENV=beta   or   make start ENV=prod"
    exit 1
    ;;
esac
