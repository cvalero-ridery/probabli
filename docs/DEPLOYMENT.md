# Deployment Guide

## Prerequisites

- Docker ≥ 24.0
- Docker Compose v2 (`docker compose`, not `docker-compose`)
- Git
- Access to Ridery Redshift cluster (VPN if required)

---

## First-time server setup

### 1. Clone the repo

```bash
git clone <repo-url> /opt/prob-connect
cd /opt/prob-connect
```

### 2. Configure credentials

```bash
cp .env.example .env
nano .env   # fill in REDSHIFT_* and BRAZE_API_KEY
```

### 3. Start services

```bash
make start ENV=prod
# or: make up   (if images are already built)
```

### 4. Run the first pipeline

```bash
make pipeline
# This takes ~2-3 minutes on first run (full Redshift query)
# Subsequent runs use cache and take ~30 seconds
```

### 5. Verify

```bash
curl http://localhost:8000/health
# → {"status":"ok","last_pipeline_run":"2026-06-16T15:47:00"}

curl http://localhost:8000/docs
# → Opens the interactive API documentation
```

Open http://localhost:5173 in a browser for the React dashboard.

---

## Keep alive with systemd

Create a systemd service to ensure Docker Compose starts on boot and restarts on failure:

```bash
cat > /etc/systemd/system/prob-connect.service << 'EOF'
[Unit]
Description=prob-connect prediction system
Requires=docker.service
After=docker.service

[Service]
Type=oneshot
RemainAfterExit=yes
WorkingDirectory=/opt/prob-connect
ExecStart=/usr/bin/docker compose up -d
ExecStop=/usr/bin/docker compose down
TimeoutStartSec=300

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable prob-connect
systemctl start prob-connect
```

Check status:
```bash
systemctl status prob-connect
journalctl -u prob-connect -f
```

---

## Daily operations

### Check service status

```bash
make status
# or: docker compose ps
```

### View logs

```bash
make logs              # all services
make logs-backend      # API server only
make logs-scheduler    # pipeline cron only
make logs-climate-sync # climate sync cron only
```

### Manually trigger climate sync

Fetches yesterday's hourly rain for all 42 Caracas H3 hexagons from Open-Meteo and upserts `climate_historical`:

```bash
make climate-sync
# or for a specific Caracas date:
docker compose exec backend python -m application.sync_climate_daily --date 2026-06-17
# backfill last 7 days ending on that date:
docker compose exec backend python -m application.sync_climate_daily --date 2026-06-17 --backfill-days 6
```

### Climate sync schedule

The `climate-sync` container runs daily at **10:00 UTC (06:00 VET)** — before the first pipeline run of the day.

Logs: `data/climate-sync.log`

### Manually trigger pipeline

```bash
make pipeline          # uses cache if available (fast)
make pipeline-force    # skips cache, full Redshift re-query (slow)
```

### Pipeline schedule

The scheduler container runs the pipeline automatically:
- **10:00 UTC** (06:00 VET)
- **16:00 UTC** (12:00 VET)
- **22:00 UTC** (18:00 VET)

Pipeline logs are written to `data/pipeline.log`.

---

## Maintenance

### Backup the database

```bash
make backup-db
# Copies predictions_history.db to data/db/backups/ with timestamp
```

### Clean old cache files

```bash
make clean-cache
# Deletes .pkl.gz files older than 1 day from data/cache/
```

### Update to latest version

```bash
make update
# Runs: git pull + docker compose build + docker compose up -d
```

### Enter a container for debugging

```bash
make shell-backend    # Python REPL, run queries, inspect DB
make shell-frontend   # nginx container
```

---

## Disk space

| Path | Typical size | Growth rate |
|---|---|---|
| `data/db/predictions_history.db` | 166 MB | ~5 MB/day (3 runs × ~1.7 MB) |
| `data/raw/*.csv` | ~10 MB per run | Accumulates — delete old files periodically |
| `data/cache/*.pkl.gz` | ~2 MB | Auto-cleaned daily |

### Rotate old CSVs (keep last 30 days)

```bash
find /opt/prob-connect/data/raw -name "ecr_driver_forecast_raw_*.csv" -mtime +30 -delete
find /opt/prob-connect/data/raw -name "ecr_driver_forecast_summary_*.csv" -mtime +30 -delete
```

Add this to cron on the host:
```bash
0 3 * * * find /opt/prob-connect/data/raw -name "*.csv" -mtime +30 -delete
```

---

## Expose to the internet (optional)

If you need the frontend accessible from outside the server, add nginx as a reverse proxy:

```nginx
# /etc/nginx/sites-available/prob-connect
server {
    listen 80;
    server_name prob-connect.yourdomain.com;

    location / {
        proxy_pass http://127.0.0.1:5173;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
    }

    location /api {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
    }
}
```

Then: `certbot --nginx -d prob-connect.yourdomain.com` for HTTPS.

---

## Troubleshooting

### Backend won't start

```bash
docker compose logs backend
# Check .env has all required REDSHIFT_* variables
```

### Pipeline fails with "connection refused"

```bash
# Test Redshift connectivity from inside the container
docker compose exec backend python -c "
from infrastructure.config.settings import get_settings
from infrastructure.database.redshift_adapter import RedshiftAdapter
print(RedshiftAdapter(get_settings())._get_connection())
"
```

### API returns empty predictions

```bash
# Check that CSV files exist in data/raw/
ls -la data/raw/ecr_driver_forecast_raw_*.csv
# Run the pipeline if no files exist
make pipeline
```

### Frontend shows "Network Error"

The frontend proxies `/api` to the backend. Check that the backend container is running:
```bash
docker compose ps backend
curl http://localhost:8000/health
```
