# Testing

## Principles

- Every OpenSpec scenario maps to at least one test (name the test after the scenario).
- Pure logic (backoff, classification, URL checks, header redaction, HMAC) → fast unit tests.
- Anything with SQL semantics (locking, unique indexes, cascades) → integration tests against **real
  PostgreSQL**. No SQLite substitutes: `SKIP LOCKED`, partial indexes and `inet`/`jsonb` behave differently.
- Outbound HTTP → `respx` to mock HTTPX in unit/integration tests; `httpbin` container for end-to-end checks.

## Layout

```text
tests/
├── conftest.py          # settings override, DB setup, async client, auth headers
├── unit/                # no DB, no network
└── integration/         # real Postgres (test database), API via httpx.AsyncClient + ASGITransport
```

## Database for tests

- Separate database `webhook_observatory_test` on the same `db` container (created by an init script).
- Session-scoped fixture runs `alembic upgrade head` once (this also tests the migrations).
- Isolation: after each test, `TRUNCATE ... RESTART IDENTITY CASCADE` over all tables.
  Rollback-per-test was rejected: it cannot test real commits or two concurrent sessions.
- Integration tests read `TEST_DATABASE_URL` from the environment (not from `.env`) and are skipped
  when it is unset. The database name must end in `_test`, because tests truncate tables.
- Worker tests call the claim/finish functions directly; concurrency tests open two sessions and
  assert each delivery is claimed once.

- Retention tests insert events with a past `received_at` (`tests/integration/retention_helpers.py`)
  and call `delete_batch()` or `sweep()` directly. To test a race, a second session holds a row
  lock while the code under test runs, and the test asserts whether it waits or skips.

## Asserting on logs

- `caplog` (pytest) captures `LogRecord`s. Our values are record attributes, not message text, so
  compare `record.getMessage()` with the event name and read attributes. A leak check must search
  `record.__dict__`, not only `caplog.text`.
- `log_lines` (`tests/conftest.py`) captures what is really written: `lines = log_lines(level,
  service)`, then `lines("ingest.accepted")` for parsed records and `lines.text` for the raw output.
  Use it for anything about the output: bound context (`request_id`, delivery ids), the fixed field
  set, JSON types. Call it inside the test, after the app exists.
- For Uvicorn's own records and for stdout/stderr, `served_app`
  (`tests/integration/server_helpers.py`) runs a real server with `capsys`.

## Asserting on metrics

Metrics are process-wide and tests share the process, so nothing resets them: assert on **deltas**.
`tests/integration/metrics_helpers.py` has `Delta()` (take it before the action, then `changes()`
lists what moved, `of(series)` reads one) and series builders such as `received("accepted")` and
`attempts("success")`. "No other series changed" is `changes() == {...}` with only what you expect.
The default test settings use `worker_metrics_port=0`, so no test opens a port unless it is about
the metrics port.

## What to cover (by area)

| Area | Examples |
|---|---|
| Unit | backoff with fixed random seed; classification table; `Retry-After` parsing (seconds and HTTP-date); URL safety (loopback, `10.x`, `169.254.169.254`, IPv6 `::1`, IPv4-mapped, userinfo, bad scheme, bad port); header redaction; HMAC valid/invalid/prefix; token hashing |
| API | auth required on every admin route; `201`/`404`/`409`/`422` paths; problem+json shape; pagination cursor stability; secrets never in responses |
| Ingest | `202` + stored raw bytes; `413` (with and without `Content-Length`); unknown/disabled/revoked → identical `404`; bad signature → `401` and nothing stored; duplicate external id → `200` duplicate; deliveries created only for active linked destinations |
| Worker | success path; retry scheduling; dead letter after max attempts; non-retryable status; lease expiry → abandoned + reclaim; stale finish updates 0 rows; disabled destination not claimed; cancel rules; replay creates new delivery |

## Commands

```powershell
docker compose run --rm api pytest                 # all
docker compose run --rm api pytest tests/unit -q   # fast loop
docker compose run --rm api pytest -k replay       # by name
```

CI (GitHub Actions): Postgres service container + `uv sync --frozen` + `ruff check` + `ruff format --check` + `pytest`.

## Definition of Done

A change is done when:

- [ ] all its spec scenarios are covered by passing tests;
- [ ] Ruff lint + format pass;
- [ ] schema changes have a reviewed Alembic migration;
- [ ] endpoints have explicit request/response models (visible in `/docs`);
- [ ] errors use problem+json; inputs have limits;
- [ ] no secrets or payloads in logs/responses;
- [ ] docs/ADRs updated if a design decision changed;
- [ ] OpenSpec change archived (`/opsx:archive`) and an Engram session summary saved.
