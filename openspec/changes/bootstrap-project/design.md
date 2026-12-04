## Context

Greenfield repository: only `CLAUDE.md`, `docs/` and `openspec/` exist. This change lays the
foundation described in `docs/architecture.md` (code layout, two processes from one image),
`docs/dev-environment.md` (Compose sketch, `.env.example`) and `docs/testing.md` (real PostgreSQL,
separate test DB). Constraints: Python 3.13, FastAPI, SQLAlchemy 2.x async + asyncpg, Alembic,
PostgreSQL 17 as the only stateful dependency, uv, Ruff, pytest-asyncio; Windows/PowerShell host
with Docker Desktop and no Makefile. The developer is learning, so non-obvious choices are explained
below. Requirements live in `specs/` (service-health, error-responses, app-configuration,
worker-process).

## Goals / Non-Goals

**Goals:**
- A minimal, typed skeleton every later change plugs into without restructuring.
- `docker compose up` → `/health` is `200`; DB down → `503`.
- One error format (problem+json) enforced from the first endpoint.
- A test harness against real PostgreSQL that also exercises the migrations, and CI that runs it.

**Non-Goals:**
- No domain tables, admin auth, ingest, outbound HTTP, structured logging, metrics.
- No production deployment hardening beyond "non-root container, no secrets in the image".

## Decisions

### D1. Layout and app factory

```text
app/
├── __init__.py
├── main.py          # create_app(settings: Settings | None = None) -> FastAPI ; app = create_app()
├── config.py        # Settings + get_settings()
├── db.py            # Base (with naming convention), create_engine(), session dependency
├── errors.py        # ProblemDetail schema, problem_response(), register_exception_handlers()
├── health/          # router.py, schemas.py, service.py (no models)
└── worker/__main__.py
migrations/          # env.py (async), script.py.mako, versions/0001_initial.py
tests/{conftest.py, unit/, integration/}
```

`create_app(settings)` builds a fresh application from a `Settings` object instead of doing work at
import time. **Why:** tests can build an app pointed at the test DB (or at an unreachable DB for the
`503` scenario) without monkeypatching globals, and `uvicorn app.main:app` still works through the
module-level `app = create_app()`.
*Alternative:* a global `app = FastAPI()` configured at import — simpler but makes per-test
configuration awkward.

### D2. Settings (`app/config.py`)

- `Settings(BaseSettings)` with `model_config = SettingsConfigDict(env_file=".env", extra="ignore",
  hide_input_in_errors=True)`.
  - `extra="ignore"`: pydantic-settings forbids unknown keys from `.env` by default; our
    `.env.example` intentionally lists settings consumed by future changes.
  - `hide_input_in_errors=True`: Pydantic's `ValidationError` normally prints `input_value=...`,
    which would leak the DB password on a bad `DATABASE_URL`. This flag removes it.
- Fields in this change: `app_env: Literal["local","test","production"] = "local"`,
  `log_level: Literal[...] = "INFO"`, `database_url: SecretStr` (validated: must start with
  `postgresql+asyncpg://`), `test_database_url: SecretStr | None = None`,
  `cors_origins: list[str]` parsed from a comma-separated string (empty → `[]`),
  `health_db_timeout_seconds: float = 2.0`, `worker_poll_interval_seconds: float = 1.0`.
- `SecretStr` makes `repr()`/`str()` print `**********`; code must call `.get_secret_value()`
  explicitly, which makes every use of a secret visible in review.
- `get_settings()` is `@lru_cache`d — read the environment once per process.
- `get_settings()` turns a `ValidationError` into a `ConfigError` that names variables as written in the
  environment (`DATABASE_URL`, not `database_url`) and never includes values.
- `ADMIN_API_KEY` / `SECRETS_ENCRYPTION_KEY` are **not** declared yet (see Resolved decision 4).

### D3. Async engine and session lifecycle (`app/db.py`)

- **Engine = one per process** (it owns the connection pool). Created in the FastAPI `lifespan`
  and stored on `app.state.engine`; `await engine.dispose()` on shutdown so connections close
  cleanly. `create_async_engine` is lazy — it does not connect until first use — so **the API starts
  even if the DB is down**, and `/health` can report `503` instead of the container crash-looping.
- Engine options: `pool_pre_ping=True` (drops dead pooled connections after a DB restart, which makes
  the "API recovers" scenario work) and `connect_args={"timeout": health_db_timeout_seconds}`
  (asyncpg connect timeout so a black-holed host fails fast).
- **Session = one per request** (a unit of work). `get_session()` dependency:
  `async with sessionmaker() as session: yield session`. `async_sessionmaker(engine,
  expire_on_commit=False)` — in async code, expired attributes would trigger implicit lazy loads,
  which are not allowed outside an awaited context; keeping objects loaded after commit avoids
  `MissingGreenlet` errors when building responses. No auto-commit: services commit explicitly, so
  transaction boundaries are visible in the code (important later for "never hold a transaction
  during an outbound HTTP call").
- `Base = DeclarativeBase` subclass with a `MetaData(naming_convention=...)` (`ix_`, `uq_`, `ck_`,
  `fk_`, `pk_`). **Why now:** constraint names get baked into migrations; deterministic names make
  later autogenerate/downgrade migrations reliable. Changing it after the first tables is painful.

### D4. Health check (`app/health/`)

- `service.check_database(engine, timeout_seconds)` runs `SELECT 1` in a task and waits for it with
  `asyncio.wait(timeout=...)`. `asyncio.timeout` was tried first and rejected: it waits for the
  cancelled query to clean up, and SQLAlchemy spends up to 2 s closing a stuck connection, so a
  paused database took ~4 s to answer.
  Any `Exception` or timeout → "unavailable". The exception is logged at WARNING with its type only
  (driver messages can contain the host/user), never returned.
- Router: `200 {"status": "ok"}` (schema `HealthResponse`), else raises a problem `503` via
  `app/errors.py`. `responses={503: {"model": ProblemDetail}}` documents it in OpenAPI.
- **Why 503 instead of always 200:** `/health` is for machines (Compose healthchecks, load balancers,
  uptime monitors). They only look at the status code; a `200` with `"db": "down"` in the body would
  be reported as healthy. `503 Service Unavailable` is the standard "I'm up but can't serve right now,
  try later". **Why a timeout:** a health endpoint that hangs is worse than one that fails — probes
  pile up and the caller can't tell "slow" from "dead".
- The health check uses the engine directly (not the request session) — it's a connectivity probe,
  not a unit of work.

### D5. problem+json (`app/errors.py`)

One module, registered once by `create_app`:

| Handler for | Result |
|---|---|
| `starlette.exceptions.HTTPException` (covers router 404/405 and `HTTPException` raised by code) | problem with that status, preserves `headers` (e.g. `Allow` on 405) |
| `RequestValidationError` | `422`, `errors: [{loc, msg}]` — `input`, `ctx`, `url` are stripped so submitted values (possibly secrets) are not echoed |
| `Exception` | `500`, generic detail, `logger.exception(...)` server-side |

- `title` = `http.HTTPStatus(status).phrase`; `instance` = `request.url.path` (path only — query
  strings may carry tokens).
- Registering for Starlette's `HTTPException` (not only FastAPI's) is the detail that makes
  unknown-route `404`s and `405`s go through our handler.
- `ProblemDetail` Pydantic model is used for OpenAPI `responses` and for building bodies.

### D6. Alembic with async engine

- `alembic init -t async migrations`, then edit `env.py`: URL comes from
  `get_settings().database_url.get_secret_value()` (never stored in `alembic.ini`, so no credentials in
  git), `target_metadata = Base.metadata`, `compare_type=True`.
- Async env pattern: create an async engine, `async with engine.connect() as conn:
  await conn.run_sync(do_run_migrations)`. **Why:** Alembic's migration API is synchronous;
  `run_sync` runs it on the async connection, so we reuse the asyncpg driver and a single
  `DATABASE_URL` instead of also installing psycopg for migrations.
- `0001_initial` is an empty revision (`upgrade`/`downgrade` = `pass`). It creates the
  `alembic_version` table and anchors the revision chain, so the first real change only adds a
  revision on top.
- Use a file template with date + slug (`file_template` in `alembic.ini`) for readable history.

### D7. Tests

- `pyproject.toml`: `asyncio_mode = "auto"`, `asyncio_default_fixture_loop_scope = "session"`,
  `asyncio_default_test_loop_scope = "session"`, `testpaths = ["tests"]`.
  **Why session loop:** asyncpg connections are bound to the event loop that created them; a
  session-scoped engine used from per-test loops fails with "attached to a different loop".
- **Separate test database `webhook_observatory_test`.** Tests create/truncate data freely; pointing
  them at the dev DB would wipe what the developer is inspecting in `/docs`. Same container, different
  database = zero extra infrastructure.
- `conftest.py`:
  1. `settings` fixture: `Settings(app_env="test", database_url=<TEST_DATABASE_URL>)`; skip
     integration tests with a clear message if `TEST_DATABASE_URL` is unset.
  2. Session fixture runs `alembic upgrade head` once against the test DB (tests the migrations too).
     **Gotcha:** our `env.py` calls `asyncio.run()`, which fails inside pytest-asyncio's running loop —
     run the Alembic command via `asyncio.to_thread(...)` (or from a sync fixture) and pass the test URL
     through Alembic `Config` attributes.
  3. `app` + `client` fixtures: `create_app(settings)` + `httpx.AsyncClient(transport=ASGITransport(app))`.
     **Gotcha:** `ASGITransport` does not run the lifespan, so the fixture wraps the client in
     `async with app.router.lifespan_context(app):` to create (and dispose) the engine.
  4. Truncate isolation fixture (Resolved decision 1) — a no-op until tables exist.
- Error-format scenarios need routes that raise/validate. They are registered on a test-only
  `APIRouter` added to the app inside the test (not shipped in `app/`).
- DB-down scenario: `create_app` with `DATABASE_URL` pointing at `127.0.0.1:1` (closed port) →
  fast connection refused → `503`. Hang scenario: monkeypatch the check's query to `asyncio.sleep`
  longer than a tiny timeout (e.g. 0.1 s).
- Unit vs integration: settings, errors, CORS, worker loop, health-down → `tests/unit` (no DB);
  health-up, migrations → `tests/integration`.

### D8. Worker placeholder (`app/worker/__main__.py`)

- `async def run(settings, stop: asyncio.Event)`: log `worker.started`, then
  `while not stop.is_set(): await asyncio.wait_for(stop.wait(), timeout=poll_interval)` (catching
  `TimeoutError`). Waiting on the event instead of `asyncio.sleep` means a stop request wakes the loop
  immediately instead of after a full interval.
- `main()`: load settings (exit non-zero on invalid config), install `SIGTERM`/`SIGINT` handlers with
  `loop.add_signal_handler(..., stop.set)`, `asyncio.run(run(...))`, log `worker.stopping`, exit 0.
  (`add_signal_handler` is Unix-only; the worker runs in a Linux container. Fall back to
  `signal.signal` if `NotImplementedError` so `python -m app.worker` also works on a Windows host.)
- **Why a placeholder now:** it fixes the shape of the system early — same image, second Compose
  service, shared settings, signal handling verified by a test — so `deliver-events` only adds claim/send
  logic. Docker sends `SIGTERM` on `docker compose stop` and `SIGKILL` 10 s later; handling it is what
  lets a future worker finish in-flight attempts instead of being killed mid-request.
- No DB access yet (no tables to poll).

### D9. Containers

- **Dockerfile**: `python:3.13-slim`; `COPY --from=ghcr.io/astral-sh/uv:<pinned> /uv /bin/uv`;
  `UV_PROJECT_ENVIRONMENT=/opt/venv`, `UV_COMPILE_BYTECODE=1`, `UV_LINK_MODE=copy`; copy
  `pyproject.toml` + `uv.lock` first and `uv sync --frozen --no-install-project` (dependency layer is
  cached until the lockfile changes), then copy the source. Two targets: `dev` (with dev deps — used by
  Compose so `docker compose run --rm api pytest` / `ruff` work) and `runtime` (`--no-dev`). Non-root
  `app` user. Venv at `/opt/venv` so bind-mounting `./app` never hides it.
- **compose.yaml**: as sketched in `docs/dev-environment.md`, with `build: {context: ., target: dev}`,
  `WATCHFILES_FORCE_POLLING=true` on `api` (Windows NTFS bind mounts don't deliver file events),
  `api`/`worker` `depends_on: db: condition: service_healthy`, worker `restart: unless-stopped`,
  `httpbin` = `mccutchen/go-httpbin` on 8080. Also mount `alembic.ini` read-only into `api`.
- **Test DB init**: `docker/postgres-init/01-create-test-db.sql` (`CREATE DATABASE
  webhook_observatory_test;`). A `.sql` file instead of `.sh` avoids the classic Windows CRLF problem
  where a checked-out shell script fails with `\r: command not found`.
- `.env.example`: full list from `docs/dev-environment.md` with fake values; `DATABASE_URL` /
  `TEST_DATABASE_URL` use host `db`.
- `.gitignore`: `.env`, `.venv/`, `__pycache__/`, `.pytest_cache/`, `.ruff_cache/`. `.dockerignore`:
  the same plus `.git`, `openspec/`, `docs/`, `.engram/`, `.claude/`.

### D10. CI (`.github/workflows/ci.yml`)

On push/PR: `ubuntu-latest`, service `postgres:17` with `POSTGRES_DB=webhook_observatory_test` and a
`pg_isready` health option, port 5432. Steps: checkout → `astral-sh/setup-uv` (cache on) →
`uv python install 3.13` → `uv sync --frozen` → `uv run ruff check .` → `uv run ruff format --check .` →
`uv run pytest`. Env: `DATABASE_URL` and `TEST_DATABASE_URL` = `postgresql+asyncpg://postgres:postgres@localhost:5432/webhook_observatory_test`.
CI runs on the host runner (not Compose) because GitHub service containers are the idiomatic, faster path.

### D11. Ruff and logging

- Ruff: `target-version = "py313"`, `line-length = 100`, rules `E,F,I,UP,B,ASYNC,S,SIM,RUF`
  (`S` = bandit security checks; ignore `S101` in `tests/`). Formatter defaults.
- Logging: `logging.basicConfig(level=settings.log_level)` in `create_app` and the worker. JSON logs are
  the `add-structured-logging` change.

## Risks / Trade-offs

- [Init scripts only run on an empty `pgdata` volume] → If the volume existed before the script was
  added, the test DB is missing. README documents `docker compose down -v` (wipes data) or
  `docker compose exec db createdb -U postgres webhook_observatory_test`.
- [Pydantic/asyncpg errors leaking `DATABASE_URL`] → `SecretStr`, `hide_input_in_errors`, health
  logs exception type only; explicit tests assert the password never appears.
- [`uvicorn --reload` not seeing edits on Windows] → `WATCHFILES_FORCE_POLLING=true`; docs recommend
  keeping the repo in the WSL2 filesystem.
- [Event-loop scope mismatches in pytest-asyncio] → session loop scope set in config from day one.
- [Single `/health` mixes liveness and readiness] → acceptable with Compose; if an orchestrator that
  restarts on failed liveness is ever used, split into `/health/live` and `/health/ready` (future change).
- [uv version drift between host, image and CI] → pin the uv image tag and `setup-uv` version; the
  `uv.lock` is the contract.

## Migration Plan

Greenfield: no data, no deploy. Rollback = revert the commit. The empty `0001_initial` revision must be
applied (`alembic upgrade head`) on every existing dev DB before the next change adds tables.

## Resolved Decisions

Resolved by the developer on 2026-12-03 (all recommendations accepted).

1. **Test isolation: truncate after each test.** `TRUNCATE ... RESTART IDENTITY CASCADE` over
   `Base.metadata.sorted_tables`. Rollback-per-test was rejected: it cannot test real commits or two
   concurrent sessions, which the `SKIP LOCKED` tests in `deliver-events` will need. Recorded in
   `docs/testing.md`.
2. **Migrations: manual.** `docker compose run --rm api alembic upgrade head`. Running upgrades
   automatically on start would race when several replicas start, and would hide a step worth learning.
   A one-shot `migrate` Compose service can be added later.
3. **`/health` failure body: problem+json (`503`).** This matches every other error. Probes only read
   the status code.
4. **`ADMIN_API_KEY` / `SECRETS_ENCRYPTION_KEY` are not declared in `Settings` yet.** Each setting is
   added, with its validation, by the change that uses it. `extra="ignore"` lets `.env.example` list
   them already.
5. **Compose healthcheck for `api`: included.** It calls `/health` with `python -c "import urllib..."`.
   It shows the service state in `docker compose ps` and demonstrates why `/health` returns `503`.
