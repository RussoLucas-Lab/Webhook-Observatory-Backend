## Why

The repository has docs and specs workflow but no code. Every later change (projects, ingest,
deliveries, worker) needs the same foundation: a runnable FastAPI app, typed settings, an async
database session, migrations, a consistent error format, a test harness against real PostgreSQL, and
CI. Building it once, deliberately and small, keeps later changes focused on domain behavior.

## What Changes

Scope follows `docs/roadmap.md` → Phase 0 → `bootstrap-project`, with no deviation except two small
additions called out below.

- **Project tooling**: uv project (`pyproject.toml`, Python 3.13, `uv.lock`), Ruff (lint + format)
  and pytest + pytest-asyncio configuration in `pyproject.toml`.
- **Application skeleton**: FastAPI app factory (`app/main.py`), settings via pydantic-settings
  (`app/config.py`), async engine + per-request session dependency + declarative `Base` (`app/db.py`),
  a single RFC 9457 problem+json error layer (`app/errors.py`).
- **`GET /health`**: unauthenticated liveness + database reachability check.
- **Migrations**: Alembic with an async `env.py`, wired to the settings and `Base.metadata`;
  one empty initial revision so `alembic upgrade head` works from day one.
- **Worker placeholder**: `python -m app.worker` starts, idles on the poll interval and stops
  cleanly on SIGTERM/SIGINT. No delivery logic.
- **Containers**: `Dockerfile` (python:3.13-slim + uv, non-root), `compose.yaml` with `db`
  (PostgreSQL 17 + healthcheck), `api`, `worker`, `httpbin` (go-httpbin on :8080);
  `docker/postgres-init/` script creating `webhook_observatory_test`; `.env.example` with fake values;
  `.gitignore` / `.dockerignore` that exclude `.env`.
- **Tests**: `tests/{unit,integration}/` with a `conftest.py` that points the app at the test
  database, runs migrations once per session and provides an `httpx.AsyncClient` over `ASGITransport`.
- **CI**: GitHub Actions workflow with a PostgreSQL 17 service: `uv sync --frozen`, `ruff check`,
  `ruff format --check`, `pytest`.
- **README** with "Run locally" (PowerShell commands, no Makefile).
- *Small additions beyond the roadmap bullets* (both cheap and needed by the next change):
  `CORS_ORIGINS` handling (empty = no CORS, the frontend lives in another repo) and an
  explicit `503` from `/health` when the database is unreachable (the roadmap only states the 200 case).

### Non-goals

- No domain tables, models or endpoints (projects, endpoints, events, deliveries come later).
- No admin authentication (`add-admin-auth-and-projects`), no ingest, no outbound HTTP.
- No structured JSON logging or `request_id` middleware (`add-structured-logging`); stdlib logging only.
- No metrics, no tracing, no rate limiting, no Redis.
- No production deployment story (TLS, secrets manager, image registry).

## Capabilities

### New Capabilities

- `service-health`: `GET /health` reports process liveness and database reachability
  (`200` when the DB answers, `503` when it does not), unauthenticated, without leaking internals.
- `error-responses`: every error the API returns (unknown route, wrong method, validation failure,
  unexpected exception) is an RFC 9457 `application/problem+json` document with a stable shape and no
  internal details.
- `app-configuration`: the API and worker load configuration from environment variables / `.env`,
  apply safe defaults, refuse to start on missing or invalid required values, and never expose
  secret values; CORS origins come from configuration.
- `worker-process`: the worker entrypoint starts, stays alive idling on the configured poll interval,
  and shuts down gracefully on termination signals.

### Modified Capabilities

None (`openspec/specs/` is empty).

## Impact

- **New code**: `app/{__init__,main,config,db,errors}.py`, `app/health/{router,schemas,service}.py`,
  `app/worker/__main__.py`, `migrations/` (Alembic), `tests/`.
- **New infra files**: `pyproject.toml`, `uv.lock`, `Dockerfile`, `.dockerignore`, `compose.yaml`,
  `.env.example`, `.gitignore`, `docker/postgres-init/01-create-test-db.sql`,
  `.github/workflows/ci.yml`, `README.md`.
- **Dependencies**: runtime `fastapi`, `uvicorn[standard]`, `pydantic-settings`, `sqlalchemy[asyncio]`,
  `asyncpg`, `alembic`; dev `pytest`, `pytest-asyncio`, `httpx`, `ruff`. (HTTPX as a runtime
  dependency, `respx` and `cryptography` arrive with the changes that use them.)
- **API surface**: only `GET /health`, plus `/docs` and `/openapi.json`.
- **Docs to update**:
  - `docs/observability.md` → Health: add the `503` problem+json case when the DB is unreachable.
  - `docs/testing.md` → record the truncate test-isolation strategy (see design resolved decisions).
  - `docs/dev-environment.md` → replace the "target sketch" note with a pointer to the real
    `compose.yaml` once it exists.
  - `docs/roadmap.md` status emoji (handled by the orchestrator, not this change's author).
- **ADRs**: none required. No accepted decision changes.
