## 1. Kick-off

- [x] 1.1 Confirm the seven Open Questions in `design.md` with the developer: library; protection of `/metrics`; how the worker exposes metrics; `result` values; where the gauges are computed; path; worker behavior when its port is busy. If any answer differs from the recommendation, update the proposal, specs, design and tasks before writing code
- [x] 1.2 Mark `add-metrics` as 🟨 (in progress) in `docs/roadmap.md`
- [x] 1.3 `uv add prometheus-client`. Check that `uv.lock` changed and that the image rebuilds (`docker compose up -d --build`). In the container, note which content-type constant the installed version exports for text format `0.0.4` (design D4)

## 2. Configuration

- [x] 2.1 `app/config.py`: add `worker_metrics_port` (default `9100`) with a validator for "`0` or `1024..65535`" (design D9). Add `WORKER_METRICS_PORT=9100` with a comment (`0` disables) to `.env.example`
- [x] 2.2 Unit tests in `tests/unit/test_config.py` for "Worker metrics port is validated": default `9100`; `0` accepted; `80`, `65536`, `-1` and `metrics` each fail with an error naming `WORKER_METRICS_PORT`; `.env.example` has the line and still loads
- [x] 2.3 `compose.yaml`: publish the worker's port as `127.0.0.1:${WORKER_METRICS_HOST_PORT:-9100}:9100` (design D9). The `api` port mapping stays as it is

## 3. Metric definitions (pure)

- [x] 3.1 Create `app/metrics/__init__.py` and `app/metrics/definitions.py` (design D2): `INGEST_RESULTS`, `ATTEMPT_OUTCOMES`, the four metric objects with their buckets, every label series created at import, the `observe_ingest()` context manager (design D3) and `record_attempt(result)` (design D7: count the outcome; observe `duration_ms / 1000` only when it is not `None`). Add comments on why everything is module level and why the default result is `error`
- [x] 3.2 Unit tests `tests/unit/test_metrics_definitions.py`: `ATTEMPT_OUTCOMES` equals the `AttemptOutcome` values minus `in_progress`; both histograms have exactly the buckets in the spec; every series of both counters is exported at `0` before any increment (render `generate_latest()` and parse it with `prometheus_client.parser`); `observe_ingest` counts the set result once and observes once; an exception that escapes with no result set counts `error` and is re-raised; `record_attempt` with `duration_ms=None` counts without observing

## 4. Counting ingest

- [x] 4.1 `app/events/ingest.py`: wrap the body of `ingest` and `below_ingest_url` in `observe_ingest()`. Set `not_found`, `too_large`, `signature_rejected`, `error` (unreadable secret) and `duplicate` where each response is decided, and `accepted` after the `ingest.accepted` log (design D3)
- [x] 4.2 A delta helper in `tests/integration/conftest.py` (or `metrics_helpers.py`) that reads a sample from `REGISTRY` before and after a block (design D11)
- [x] 4.3 Integration tests `tests/integration/test_ingest_metrics.py` for "Every ingest request is counted once with its result": accepted (+1, no other series changed); duplicate (+1 `duplicate`, `accepted` unchanged); unknown, disabled and revoked tokens (`not_found`); a path below an ingest URL (`not_found`); oversized body (`too_large`); wrong signature (`signature_rejected`); unreadable secret (`error`); storing that fails unexpectedly (`error`, no `accepted`); `GET /ingest/T` → `405` changes nothing
- [x] 4.4 Same file, for "Ingest duration is observed": two counted requests add two to `_count`; a `405` adds none

## 5. The `/metrics` route and the gauges

- [x] 5.1 Create `app/metrics/service.py` with the gauge SQL of design D5 (with a comment that points to `_CLAIM`, and a matching comment in `app/worker/claim.py`). It runs on its own connection inside `asyncio.timeout(HEALTH_DB_TIMEOUT_SECONDS)`. Add `render(engine, settings)` from design D6: the default registry, plus a per-scrape registry with both gauges, or without them and with `metrics.database_unavailable` when the query fails
- [x] 5.2 Create `app/metrics/router.py` with `GET /metrics` (`require_admin`, tag `metrics`, text response documented in OpenAPI, `401` model) and mount it in `app/main.py` next to `health_router` (design D4)
- [x] 5.3 Integration tests `tests/integration/test_metrics_api.py` for "The API exposes metrics in the Prometheus text format": `200` with the key, the content type starts with `text/plain; version=`, and the four `# TYPE` lines are there; `401` problem+json without a key and no metric family in the body; `/openapi.json` has `/metrics` `get` with the admin scheme; a freshly built app shows all six `result` series
- [x] 5.4 Same file, for "Queue gauges are computed from the database on each scrape": insert deliveries (three due to an active destination, one `retry_scheduled` in the future, one due to a disabled destination) → `due` is `3`; two `dead_letter` and one `succeeded` → `dead_letter` is `2`; change a row between two scrapes → the second scrape follows the database; one transaction locks a due row with `FOR UPDATE` while a scrape runs → the scrape returns without waiting, and a claim with `SKIP LOCKED` running at the same time as a scrape is not blocked
- [x] 5.5 Same file, for "A database failure does not fail the scrape": with an unreachable database (the technique of `test_health.py`) → `200`, counters present, no gauge samples, one `WARNING` `metrics.database_unavailable` with `error_type` and no host, user or password in the body or the record; with a 1 s timeout and a slow query → about one second, `200`, no gauges
- [x] 5.6 `admin-auth` delta in `tests/integration/test_admin_auth.py`: the "every admin route is protected" test also calls `GET /metrics`; new test showing that `GET /metrics` and `GET /api/v1/projects` with `Bearer wrong-key` get the same `401` body and `WWW-Authenticate`; `/health` is still public

## 6. Worker metrics

- [x] 6.1 `app/worker/__main__.py::_process`: call `record_attempt(result)` only when `finish` returned `owned`, before `_log_result` (design D7). `run`: count `abandoned` for each entry of `batch.recovered`, in the loop that logs `delivery.lease_expired`
- [x] 6.2 `run`: start `start_http_server(settings.worker_metrics_port, addr="0.0.0.0")` before the loop when the port is not `0`, with `# noqa: S104` and a comment; on `OSError` log `worker.metrics_unavailable` (`error_type`) and go on; `server.shutdown()` in the existing `finally` (design D8)
- [x] 6.3 Integration tests `tests/integration/test_worker_metrics.py` for "Every recorded attempt is counted with its outcome", using the existing worker helpers and respx: `200` → `success` +1 and nothing else; `503` and `400` → `retryable_error` and `permanent_error` +1 each; timeout → `retryable_error`; expired lease recovered → `abandoned` +1; lost lease → the first worker's three non-`abandoned` series unchanged; a fresh process shows all four `outcome` series
- [x] 6.4 Same file, for "Destination response time is observed": `200` and `503` add two to `_count`; a destination that resolves to a private address with `ALLOW_PRIVATE_DESTINATIONS=false` adds nothing to `_count`, and `permanent_error` +1
- [x] 6.5 Same file, for "The worker exposes its own metrics": `run()` on a free port → `GET http://127.0.0.1:<port>/metrics` is `200` with the two `# TYPE` lines, and the socket is closed after `stop`; port `0` → a delivery succeeds and no socket is listening; the port is held by a test socket → one `WARNING` `worker.metrics_unavailable` and a delivery still reaches `succeeded`

## 7. Security sweep

- [x] 7.1 Integration test `tests/integration/test_metrics_secrets.py` for "Metrics never carry identifiers, URLs or payload data": the markers from the spec in the token, destination URL and auth header, body, `X-Event-Id` and query. Deliver the event, scrape the API's `/metrics` and the worker's port, and check that neither body contains any marker, the event id or the delivery id
- [x] 7.2 Same file, "Labels are a closed set": after requests of every result and attempts of every outcome, parse both bodies with `prometheus_client.parser` and assert that every `webhook_` sample has only `result`, `outcome` or `le` labels, with values from `INGEST_RESULTS` and `ATTEMPT_OUTCOMES`
- [x] 7.3 Run the existing leak and logging tests unchanged (`test_log_secrets.py`, `test_ingest_logging.py`, `test_worker_logging.py`, the guard test for `extra=` keys): all green, and the two new events use only fields from the fixed set

## 8. Docs

- [x] 8.1 Write `docs/decisions/0013-metrics.md` from the template (design D10), reflecting the answers to the Open Questions, and add it to the ADR list in `docs/README.md` if one is kept there
- [x] 8.2 Rewrite `docs/observability.md` § Metrics: the final table (name, type, labels and values, process, what increments it), the two targets and their protection, the database-failure behavior, known limits (resets on restart, one target per process, both processes export every family, `abandoned` lags by one lease), an example scrape config for Prometheus with `authorization`, and the two new log events in the catalogue
- [x] 8.3 `docs/api.md` (`GET /metrics`, auth, content type, link to observability.md); `docs/security.md` (metrics exposure, the label rule, why the worker port has no auth and is published on loopback only); `docs/architecture.md` (`app/metrics/`, the worker's metrics port); `docs/dev-environment.md` and `README.md` (reading both endpoints with `curl.exe` / `Invoke-WebRequest`, filtering for `webhook_` lines); `docs/testing.md` (asserting metric deltas)

## 9. Quality gates

- [x] 9.1 Run `docker compose run --rm api ruff check . --fix` and `docker compose run --rm api ruff format .`. Both must be clean, and the only new `noqa` is the commented `S104`
- [x] 9.2 Run the full `docker compose run --rm api pytest`. Everything must be green, and every scenario of the three delta specs (`metrics`, `admin-auth`, `app-configuration`) must map to a test from groups 2 to 7
- [x] 9.3 Check that no schema change slipped in: `docker compose run --rm api alembic check` reports no pending operations
- [x] 9.4 OpenAPI check: `/openapi.json` differs from the one on `main` only by `/metrics` (and its tag); `/docs` loads and shows the route with the lock icon
- [x] 9.5 Demo check with Compose (`docker compose up -d --build`): `curl` `/metrics` without a key → `401`, with the key → `200`; send webhooks (accepted, duplicate, unknown token, bad signature) and see each `result` series move; deliver to httpbin and see `success` and the duration histogram on `127.0.0.1:9100/metrics`; point a destination at `/status/500` and watch `retryable_error` and then `webhook_deliveries_dead_letter` rise; `docker compose stop worker`, send webhooks and watch `webhook_deliveries_due` grow on the API while the worker target stops answering; `docker compose start worker` and watch it drain to `0`
- [x] 9.6 Security check against the `docs/security.md` checklist: read both metrics bodies from the demo by eye for ids, URLs, hosts and tokens
- [ ] 9.7 Mark the change ✅ in `docs/roadmap.md` when archiving
