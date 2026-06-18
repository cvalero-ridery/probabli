#!/usr/bin/env bash
# run_pipeline.sh — Run the prediction pipeline inside the backend container.
# Usage:
#   ./scripts/run_pipeline.sh              # normal run (uses cache if available)
#   ./scripts/run_pipeline.sh --force      # skip cache, full Redshift re-query

set -euo pipefail

FORCE=""
if [[ "${1:-}" == "--force" ]]; then
  FORCE="--force-refresh"
  echo "[pipeline] Force refresh — skipping cache."
fi

echo "[pipeline] Starting at $(date '+%Y-%m-%d %H:%M:%S')"
docker compose exec backend python -m application.run_pipeline $FORCE
echo "[pipeline] Finished at $(date '+%Y-%m-%d %H:%M:%S')"
