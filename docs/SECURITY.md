# Security — Secret Management

## Rules

1. **Never commit `.env`** — it is in `.gitignore`. The `.env.example` file (safe to commit) has placeholder values only.
2. **Never hardcode credentials** — no API keys, passwords, or hostnames in Python or TypeScript source files.
3. **Never log credentials** — the API logs requests but not the values of environment variables.
4. **Rotate after exposure** — if a credential is ever committed or logged, rotate it immediately.

## What goes in `.env`

| Variable | What it is | Where it's used |
|---|---|---|
| `REDSHIFT_HOST` | Cluster hostname | `infrastructure/config/settings.py` |
| `REDSHIFT_PORT` | Port (default 5439) | `infrastructure/config/settings.py` |
| `REDSHIFT_DB` | Database name | `infrastructure/config/settings.py` |
| `REDSHIFT_USER` | IAM username | `infrastructure/config/settings.py` |
| `REDSHIFT_PASSWORD` | IAM password | `infrastructure/config/settings.py` |
| `BRAZE_ENDPOINT` | Braze REST URL | `api/routes/push.py` |
| `BRAZE_API_KEY` | Braze REST API key | `api/routes/push.py` |

## How secrets are loaded

`pydantic-settings` reads `.env` at startup and validates all required fields. If any required variable is missing, the application fails fast with a clear error message — it will not start with missing credentials.

```python
# infrastructure/config/settings.py
from pydantic_settings import BaseSettings

class Settings(BaseSettings):
    redshift_password: str   # required — no default
    braze_api_key: str       # required — no default
    ...
```

## What the frontend knows

The React frontend **never sees credentials**. It talks only to the backend API at `localhost:8000`. The Braze API key stays on the server.

## Credential rotation

### Redshift password
1. Update in AWS IAM
2. Update `.env` on the server
3. `docker compose restart backend scheduler`

### Braze API key
1. Revoke old key in Braze dashboard
2. Create new key
3. Update `BRAZE_API_KEY` in `.env`
4. `docker compose restart backend`

## Files that were previously insecure (fixed)

| Old file | Problem | Fix |
|---|---|---|
| `connect.txt` | Redshift password in plaintext | Deleted — credentials in `.env` |
| `push_server.py` | Braze token hardcoded on line 18 | Removed — reads from `settings.braze_api_key` |
