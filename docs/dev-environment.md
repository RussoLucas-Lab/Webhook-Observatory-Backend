# Development environment

Everything runs in Docker. The host only needs tools for editing, OpenSpec and Engram.

## Prerequisites (Windows)

| Tool | Why | Check |
|---|---|---|
| Docker Desktop (WSL2 backend) | runs api, worker, db, httpbin | `docker compose version` |
| Git | two repos: backend and frontend | `git --version` |
| uv | lockfile + editor IntelliSense (`.venv`) | `uv --version` |
| Node.js ≥ 20.19 | OpenSpec CLI | `node --version` |
| OpenSpec | SDD workflow | `openspec --version` |
| Engram | session memory for Claude Code | `engram version` |

**Hot reload on Windows:** file-change events from an NTFS folder don't always reach containers.
Either keep the repo inside the WSL2 filesystem (`\\wsl$\...`, recommended, also faster), or set
`WATCHFILES_FORCE_POLLING=true` for the `api` service.

## First-time setup

```powershell
git clone <repo> webhook-observatory-backend
cd webhook-observatory-backend
copy .env.example .env          # then replace ADMIN_API_KEY and SECRETS_ENCRYPTION_KEY
docker compose up -d --build
docker compose run --rm api alembic upgrade head
start http://localhost:8000/docs
```

Generate secrets (the first prints an admin API key, the second a Fernet key):

```powershell
docker compose run --rm api python -c "import secrets; print(secrets.token_urlsafe(32))"
docker compose run --rm api python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

`SECRETS_ENCRYPTION_KEY` is required: the API and the worker refuse to start without a valid Fernet
key. The value in `.env.example` is a fake one, for local use only. Changing the key makes stored
auth headers unreadable; set them again with `PATCH /api/v1/destinations/{id}`.

## Services (compose.yaml)

| Service | Image / command | Port | Notes |
|---|---|---|---|
| `db` | `postgres:17` | 5432 | volume `pgdata`; init script creates `webhook_observatory_test` |
| `api` | app image, `uvicorn app.main:app --host 0.0.0.0 --reload` | 8000 | bind-mounts `./app` in dev |
| `worker` | app image, `python -m app.worker` | 9100 | metrics only; `--scale worker=N` needs the `ports` mapping removed (replicas would clash on the host port) |
| `httpbin` | `mccutchen/go-httpbin` | 8080 | demo destination: `/status/500`, `/status/200`, `/delay/5` |

The definition lives in [`compose.yaml`](../compose.yaml) and [`Dockerfile`](../Dockerfile). Notes:

- Published ports are bound to `127.0.0.1` only.
- `DB_HOST_PORT` changes the host port of `db` if 5432 is taken by a local PostgreSQL.
  `WORKER_METRICS_HOST_PORT` does the same for the worker's metrics port (inside the container
  `WORKER_METRICS_PORT` is `9100`).
- The Dockerfile has a `dev` target (with pytest and Ruff, used by Compose) and a `runtime` target.
  The virtualenv lives in `/opt/venv` and processes run as a non-root user.

## Environment variables (`.env.example`)

```dotenv
APP_ENV=local
LOG_LEVEL=INFO
PUBLIC_BASE_URL=http://localhost:8000          # used to build ingest_url
CORS_ORIGINS=

DATABASE_URL=postgresql+asyncpg://postgres:postgres@db:5432/webhook_observatory
TEST_DATABASE_URL=postgresql+asyncpg://postgres:postgres@db:5432/webhook_observatory_test
HEALTH_DB_TIMEOUT_SECONDS=2
DB_HOST_PORT=5432                              # Compose only

ADMIN_API_KEY=change-me-to-a-long-random-string
READONLY_API_KEY=                              # optional, GET only; public data only (security.md)
SECRETS_ENCRYPTION_KEY=<fernet-key>            # required; generate one (see above)

MAX_INGEST_BODY_BYTES=1048576
MAX_REQUEST_BODY_BYTES=65536                   # request bodies outside ingest
RETRY_BASE_DELAY_SECONDS=5
RETRY_MAX_DELAY_SECONDS=900
ALLOW_PRIVATE_DESTINATIONS=true                 # local only! defaults to false in code
ALLOWED_DESTINATION_PORTS=80,443,8080,8443

WORKER_POLL_INTERVAL_SECONDS=1
WORKER_BATCH_SIZE=10
# Port of the worker's metrics endpoint. 0 disables it
WORKER_METRICS_PORT=9100
LEASE_SECONDS=60

# Events older than this are deleted by the worker. 0 disables retention
RETENTION_DAYS=7
RETENTION_INTERVAL_SECONDS=3600
RETENTION_BATCH_SIZE=500

# Public demo mode (deployment.md). Requires READONLY_API_KEY
DEMO_MODE=false
CLIENT_IP_HEADER=                              # header with the visitor's address behind a proxy
PORT=8000                                      # only read by `python -m app.demo`
```

Never commit `.env`.

## Everyday commands

No Makefile (PowerShell). See also `CLAUDE.md`.

```powershell
docker compose up -d --build
docker compose logs -f api worker
docker compose run --rm api alembic upgrade head
docker compose run --rm api alembic revision --autogenerate -m "add deliveries"
docker compose run --rm api pytest
docker compose run --rm api ruff check . --fix; docker compose run --rm api ruff format .
docker compose exec db psql -U postgres webhook_observatory
docker compose down          # keep data
docker compose down -v       # wipe database
```

Add a dependency: `uv add httpx` (or `uv add --dev respx`), commit `pyproject.toml` + `uv.lock`, rebuild.

## Reading the logs

Both processes write one JSON object per line ([observability.md](observability.md)). In
PowerShell:

```powershell
# Parse the lines (the filter skips Compose messages and the --reload supervisor's plain text)
$logs = docker compose logs --no-log-prefix api worker |
    Where-Object { $_ -like '{*' } | ForEach-Object { $_ | ConvertFrom-Json } | Sort-Object timestamp
$logs | Format-Table timestamp, service, level, message, event_id
# One request, by the X-Request-ID of its response
$logs | Where-Object request_id -eq 'demo-1' | Format-List
# The same webhook in both processes
$logs | Where-Object event_id -eq '<event_id>' | Format-Table timestamp, service, message, attempt_number
```

## Reading the metrics

Two targets ([observability.md](observability.md#metrics)). In PowerShell:

```powershell
$key = '<ADMIN_API_KEY from .env>'
# API: ingest results, ingest duration, queue gauges (admin key required)
curl.exe -s -H "Authorization: Bearer $key" http://localhost:8000/metrics | Select-String '^webhook_'
# Worker: attempts by outcome, destination response time (no key, loopback only)
(Invoke-WebRequest http://127.0.0.1:9100/metrics -UseBasicParsing).Content -split "`n" |
    Select-String '^webhook_'
```

## Trying retention

The worker sweeps when it starts, so a restart is the trigger. Age an event by hand and watch it go
(the event needs no unfinished delivery):

```powershell
docker compose exec db psql -U postgres webhook_observatory -c "UPDATE events SET received_at = now() - interval '8 days' WHERE id = '<event_id>'"
docker compose restart worker
docker compose logs worker --since 1m | Select-String retention
(Invoke-WebRequest http://127.0.0.1:9100/metrics -UseBasicParsing).Content -split "`n" |
    Select-String '^webhook_events_deleted_total'
```

Local events older than `RETENTION_DAYS` are deleted too. Set `RETENTION_DAYS=0` to keep them.

## Try it with curl (PowerShell: use `curl.exe`)

```powershell
$K = "Bearer <ADMIN_API_KEY>"
curl.exe -s -X POST localhost:8000/api/v1/projects -H "Authorization: $K" -H "Content-Type: application/json" -d '{\"name\":\"Demo Payments\"}'
curl.exe -s -X POST localhost:8000/ingest/<token> -H "Content-Type: application/json" -d '{\"id\":\"evt_demo_001\"}'
```

## Bruno

[`bruno/`](../bruno/) is a [Bruno](https://www.usebruno.com) collection: one request per API
operation, plus a `demo/` folder that plays the [demo scenario](product.md#demo-scenario) step by
step (ids and the ingest token are captured between requests, so there is no copy-paste).

1. Install the Bruno desktop app (https://www.usebruno.com).
2. **Open Collection** and select the `bruno/` folder.
3. Select the `local` environment (top right).
4. Set the secret variable `adminApiKey` to `ADMIN_API_KEY` from your `.env`.

Bruno keeps the values of secret variables in its own local storage, never in the `.bru` files, so
`git status` stays clean. The committed environment only declares that `adminApiKey` and
`ingestToken` exist.

- `demo/` sends deliveries to `http://httpbin:8080`, so it needs `ALLOW_PRIVATE_DESTINATIONS=true`
  (the value in `.env.example`). The dead-letter step takes about 90 seconds with the default
  retry settings: re-send "watch delivery" until it shows `dead_letter`.
- Keep the collection in the `.bru` file format. `tests/unit/test_request_collection.py` parses the
  `.bru` files and fails if an OpenAPI operation has no request, if a request matches no operation,
  or if a credential is committed. **Adding an endpoint means adding a request.**

## OpenSpec setup

```powershell
npm install -g @fission-ai/openspec@latest
cd webhook-observatory-backend
openspec init            # choose Claude Code
```

`init` creates `openspec/` (specs, changes, `config.yaml`) and the Claude Code skills/commands.
Then replace `openspec/config.yaml` with the version from this repo (it carries the project context
and rules). Core commands inside Claude Code: `/opsx:explore`, `/opsx:propose <name>`, `/opsx:apply`,
`/opsx:archive`. More commands (`/opsx:new`, `/opsx:ff`, `/opsx:verify`…) via `openspec config profile`
+ `openspec update`. After upgrading OpenSpec, run `openspec update`.

## Engram setup

1. Install the binary (Windows: download the latest release from
   https://github.com/Gentleman-Programming/engram/releases, put `engram.exe` in a folder on `PATH`).
2. `engram setup claude-code` and restart Claude Code.
3. `git init` the repo **before** the first Claude session so Engram binds memories to a stable project name.
   Backend and frontend repos become separate Engram projects.
4. Browse memories with `engram tui`; search with `engram search "<query>"`.

The memory protocol Claude follows is in `CLAUDE.md` §6.
