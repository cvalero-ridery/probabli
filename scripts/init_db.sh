#!/usr/bin/env bash
# init_db.sh — Initialize the SQLite predictions database.
# Run once on first deploy, or any time the DB file is missing.
# Safe to run multiple times (idempotent).

set -euo pipefail

echo "[init_db] Initializing predictions database..."
docker compose exec backend python -c "
from pathlib import Path
import os
db_path = Path(os.environ.get('DB_PATH', '/app/data/db/predictions_history.db'))
db_path.parent.mkdir(parents=True, exist_ok=True)
from infrastructure.database.sqlite_adapter import SQLiteAdapter
SQLiteAdapter(db_path).init_schema()
print(f'  Database ready at {db_path}')
"
echo "[init_db] Done."
