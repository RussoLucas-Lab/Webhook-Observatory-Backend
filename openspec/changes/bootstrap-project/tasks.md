> Open questions resolved on 2026-12-03 — see "Resolved Decisions" in `design.md`.

## 1. Project tooling

- [x] 1.1 `uv init` a Python 3.13 project; set name/version in `pyproject.toml`; add runtime deps (`fastapi`, `uvicorn[standard]`, `pydantic-settings`, `sqlalchemy[asyncio]`, `asyncpg`, `alembic`) and dev deps (`pytest`, `pytest-asyncio`, `httpx`, `ruff`); commit `uv.lock`. Verify: `uv sync` succeeds.
- [x] 1.2 Configure Ruff in `pyproject.toml` (py313, line-length 100, rules `E,F,I,UP,B,ASYNC,S,SIM,RUF`, `S101` ignored in `tests/`). Verify: `uv run ruff check .` passes on the empty project.
- [x] 1.3 Configure pytest in `pyproject.toml` (`asyncio_mode = "auto"`, session loop scope for fixtures and tests, `testpaths = ["tests"]`); create `tests/{unit,integration}/__init__.py` and an empty `tests/conftest.py`. Verify: `uv run pytest` runs (no tests collected is OK).
- [x] 1.4 Add `.gitignore` (`.env`, `.venv/`, caches) and `.dockerignore`. Verify: creating `.env` does not show in `git status` (scenario ".env is ignored by git").

## 2. Settings (`app-configuration`)

- [x] 2.1 Create `app/__init__.py` and `app/config.py` with `Settings` (fields, `SecretStr` DB URLs, asyncpg scheme validator, comma-separated `cors_origins`, `extra="ignore"`, `hide_input_in_errors=True`) and cached `get_settings()`.
- [x] 2.2 Unit tests in `tests/unit/test_config.py`, one per scenario: env overrides `.env`, unknown vars ignored, missing `DATABASE_URL`, wrong driver, invalid `APP_ENV`, defaults applied, repr hides password, startup error hides password.
- [x] 2.3 Write `.env.example` (full list from `docs/dev-environment.md`, fake values, `db` host) and a unit test that loads settings from it (scenario "Example file loads").

## 3. Errors (`error-responses`)

- [x] 3.1 Create `app/errors.py`: `ProblemDetail` model, `problem_response()` helper, handlers for Starlette `HTTPException`, `RequestValidationError` (strip `input`/`ctx`/`url`) and `Exception` (generic 500 + `logger.exception`), `register_exception_handlers(app)`.
- [x] 3.2 Create `app/main.py` with `create_app(settings=None)` that registers the handlers, CORS middleware (only when `cors_origins` is non-empty), `logging.basicConfig`, and `app = create_app()`.
- [ ] 3.3 Unit tests in `tests/unit/test_errors.py` using a test-only router: unknown route 404, `POST /health` 405 with `Allow`, deliberate 409, invalid body field 422, values not echoed, malformed JSON 422, unhandled exception 500 without leaking + error logged (`caplog`).
- [x] 3.4 Unit tests in `tests/unit/test_cors.py`: CORS disabled by default, allowed origin preflight, disallowed origin.

## 4. Database and health (`service-health`)

- [ ] 4.1 Create `app/db.py`: `Base` with naming convention, engine factory (`pool_pre_ping`, asyncpg connect timeout), `async_sessionmaker(expire_on_commit=False)`, `get_session()` dependency; create/dispose the engine in `create_app`'s lifespan.
- [ ] 4.2 Create `app/health/{schemas,service,router}.py`: `HealthResponse`, `check_database(engine, timeout)` with `asyncio.timeout`, `GET /health` returning `200` or `503` problem (documented in `responses`); include router in `create_app`.
- [ ] 4.3 Unit tests in `tests/unit/test_health.py` (no DB): unreachable DB (`127.0.0.1:1`) → 503 problem+json, failure body hides host/user/password/driver text, check does not hang (patched slow query + tiny timeout), OpenAPI documents `/health` with `200` and `503`.

## 5. Alembic

- [ ] 5.1 `alembic init -t async migrations`; edit `alembic.ini` (no URL, date-based `file_template`) and `migrations/env.py` (URL from settings or from `Config` attribute override, `target_metadata = Base.metadata`, `compare_type=True`, `run_sync` pattern).
- [ ] 5.2 Create the empty `0001_initial` revision; review it by hand. Verify: `alembic upgrade head` then `alembic downgrade base` both succeed against the dev DB.

## 6. Test harness against PostgreSQL

- [ ] 6.1 Fill `tests/conftest.py`: test `Settings` from `TEST_DATABASE_URL` (skip integration tests with a message if unset), session fixture running `alembic upgrade head` via `asyncio.to_thread`, `app` + `client` fixtures (lifespan context + `ASGITransport`), truncate-after-each-test isolation fixture over `Base.metadata.sorted_tables` (no-op until tables exist).
- [ ] 6.2 Integration tests in `tests/integration/test_health.py`: DB reachable → `200 {"status":"ok"}` with `application/json`; no credentials required; migrations applied (`alembic_version` row equals head).
- [ ] 6.3 Integration test for "API recovers when the database comes back": first request against a disposed/broken pool returns 503, then after restoring the engine/pool the next request returns 200 without recreating the app (document approach in the test docstring).

## 7. Worker placeholder (`worker-process`)

- [ ] 7.1 Create `app/worker/__init__.py` and `app/worker/__main__.py`: `run(settings, stop_event)` loop waiting on the event with the poll-interval timeout, `main()` with settings loading (non-zero exit on invalid config), signal handlers (fallback for Windows), `worker.started` / `worker.stopping` logs.
- [ ] 7.2 Unit tests in `tests/unit/test_worker.py`: starts and logs `worker.started`; stop requested with 60 s interval returns within 1 s and logs `worker.stopping`; missing `DATABASE_URL` → non-zero exit naming the setting.

## 8. Containers

- [ ] 8.1 Write `Dockerfile` (python:3.13-slim, pinned uv, `/opt/venv`, cached dependency layer, `dev` and `runtime` targets, non-root user).
- [ ] 8.2 Write `docker/postgres-init/01-create-test-db.sql`.
- [ ] 8.3 Write `compose.yaml` (`db` with healthcheck + init mount + `pgdata`, `api` target dev with reload + `WATCHFILES_FORCE_POLLING` + mounts incl. `alembic.ini`, `worker`, `httpbin` on 8080; `api` healthcheck calling `/health`).
- [ ] 8.4 Manual acceptance: `docker compose up -d --build`, `docker compose run --rm api alembic upgrade head`, `curl.exe localhost:8000/health` → 200; `curl.exe localhost:8080/status/200` → 200; `docker compose stop db` → `/health` 503; `docker compose start db` → 200 again; `docker compose stop worker` exits promptly with `worker.stopping` in logs.
- [ ] 8.5 Verify inside Compose: `docker compose run --rm api pytest` and `docker compose run --rm api ruff check .` pass.

## 9. CI

- [ ] 9.1 Write `.github/workflows/ci.yml` (postgres:17 service with `webhook_observatory_test`, `setup-uv`, Python 3.13, `uv sync --frozen`, `ruff check`, `ruff format --check`, `pytest`, DB URL env vars).
- [ ] 9.2 Push a branch and confirm the workflow is green (developer step; requires a GitHub remote).

## 10. Docs and wrap-up

- [ ] 10.1 Write `README.md` with "Run locally" (PowerShell commands from `docs/dev-environment.md`, test DB volume gotcha, links to `docs/`).
- [ ] 10.2 Update `docs/observability.md` (health `503` problem+json + timeout), `docs/testing.md` (truncate isolation strategy) and `docs/dev-environment.md` (point to real `compose.yaml` instead of the sketch).
- [ ] 10.3 Run `ruff check .` and `ruff format --check .` on the whole repo; fix findings.
- [ ] 10.4 Confirm every spec scenario maps to a test (or to the manual check in 8.4 for "Compose up then health" and "Stop signal"); save the testing convention to Engram (`conventions/testing`).
- [ ] 10.5 Update `docs/roadmap.md` status for `bootstrap-project` when archived (✅).
