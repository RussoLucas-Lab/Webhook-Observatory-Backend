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
copy .env.example .env          # then fill ADMIN_API_KEY and SECRETS_ENCRYPTION_KEY
docker compose up -d --build
docker compose run --rm api alembic upgrade head
start http://localhost:8000/docs
```

Generate secrets:

```powershell
docker compose run --rm api python -c "import secrets; print(secrets.token_urlsafe(32))"
docker compose run --rm api python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

## Services (compose.yaml)

| Service | Image / command | Port | Notes |
|---|---|---|---|
| `db` | `postgres:17` | 5432 | volume `pgdata`; init script creates `webhook_observatory_test` |
| `api` | app image, `uvicorn app.main:app --host 0.0.0.0 --reload` | 8000 | bind-mounts `./app` in dev |
| `worker` | app image, `python -m app.worker` | — | scale with `--scale worker=N` |
| `httpbin` | `mccutchen/go-httpbin` | 8080 | demo destination: `/status/500`, `/status/200`, `/delay/5` |

Target sketch (finalized in the `bootstrap-project` change):

```yaml
services:
  db:
    image: postgres:17
    environment:
      POSTGRES_USER: postgres
      POSTGRES_PASSWORD: postgres
      POSTGRES_DB: webhook_observatory
    ports: ["5432:5432"]
    volumes:
      - pgdata:/var/lib/postgresql/data
      - ./docker/postgres-init:/docker-entrypoint-initdb.d:ro
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U postgres"]
      interval: 5s
      retries: 10

  api:
    build: .
    command: uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
    env_file: .env
    ports: ["8000:8000"]
    volumes: ["./app:/app/app", "./tests:/app/tests", "./migrations:/app/migrations"]
    depends_on: { db: { condition: service_healthy } }

  worker:
    build: .
    command: python -m app.worker
    env_file: .env
    volumes: ["./app:/app/app"]
    depends_on: { db: { condition: service_healthy } }
    restart: unless-stopped

  httpbin:
    image: mccutchen/go-httpbin
    ports: ["8080:8080"]

volumes:
  pgdata:
```

Dockerfile idea: `python:3.13-slim`, copy `uv` from `ghcr.io/astral-sh/uv`, `uv sync --frozen --no-dev`
(dev image includes dev deps), put `/app/.venv/bin` on `PATH`, run as a non-root user.

## Environment variables (`.env.example`)

```dotenv
APP_ENV=local
LOG_LEVEL=INFO
PUBLIC_BASE_URL=http://localhost:8000          # used to build ingest_url
CORS_ORIGINS=

DATABASE_URL=postgresql+asyncpg://postgres:postgres@db:5432/webhook_observatory
TEST_DATABASE_URL=postgresql+asyncpg://postgres:postgres@db:5432/webhook_observatory_test

ADMIN_API_KEY=change-me-to-a-long-random-string
SECRETS_ENCRYPTION_KEY=change-me-fernet-key

MAX_INGEST_BODY_BYTES=1048576
DEFAULT_DELIVERY_TIMEOUT_MS=10000
DEFAULT_MAX_ATTEMPTS=5
RETRY_BASE_DELAY_SECONDS=5
RETRY_MAX_DELAY_SECONDS=900
ALLOW_PRIVATE_DESTINATIONS=true                 # local only! defaults to false in code
ALLOWED_DESTINATION_PORTS=80,443,8080,8443

WORKER_POLL_INTERVAL_SECONDS=1
WORKER_BATCH_SIZE=10
WORKER_CONCURRENCY=10
LEASE_SECONDS=60

DEFAULT_RETENTION_DAYS=7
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

## Try it with curl (PowerShell: use `curl.exe`)

```powershell
$K = "Bearer <ADMIN_API_KEY>"
curl.exe -s -X POST localhost:8000/api/v1/projects -H "Authorization: $K" -H "Content-Type: application/json" -d '{\"name\":\"Demo Payments\"}'
curl.exe -s -X POST localhost:8000/ingest/<token> -H "Content-Type: application/json" -d '{\"id\":\"evt_demo_001\"}'
```

A `requests.http` file (VS Code REST Client) or a Bruno collection with the demo flow is a good
addition in the final docs change.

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
