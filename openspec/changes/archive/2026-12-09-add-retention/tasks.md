## 1. Kick-off

- [x] 1.1 Confirm the eight Open Questions in `design.md` with the developer: setting name; how to disable and valid range; where the sweep runs; coordination between replicas; dead-letter events; replay race; timing defaults and first run; what is logged and counted. If any answer differs from the recommendation, update the proposal, specs, design and tasks before writing code
- [x] 1.2 Mark `add-retention` as 🟨 (in progress) in `docs/roadmap.md`

## 2. Configuration

- [x] 2.1 `app/config.py`: add `retention_days` (default `7`, validator "`0` or `1..3650`"), `retention_interval_seconds` (`Field(default=3600, ge=60, le=86_400)`) and `retention_batch_size` (`Field(default=500, ge=1, le=10_000)`) with short comments (design D7)
- [x] 2.2 `.env.example`: replace `DEFAULT_RETENTION_DAYS=7` with `RETENTION_DAYS=7` (comment: `0` disables; keep it longer than provider retry windows), `RETENTION_INTERVAL_SECONDS=3600` and `RETENTION_BATCH_SIZE=500`
- [x] 2.3 Unit tests in `tests/unit/test_config.py` for "Retention settings are validated": defaults; `RETENTION_DAYS=0` accepted; custom values accepted; each invalid value (`-1`, `3651`, `week`; `59`, `86401`, `hourly`; `0`, `10001`, `many`) fails with an error naming its variable; `.env.example` has the three lines, no `DEFAULT_RETENTION_DAYS`, and still loads

## 3. Logging field and metric

- [x] 3.1 `app/logging_config.py`: add `deleted_count` to `DETAIL_FIELDS`. Extend the formatter unit test in `tests/unit/test_logging_config.py` for the scenario "Deleted count is a number"
- [x] 3.2 `app/metrics/definitions.py`: add `EVENTS_DELETED = Counter("webhook_events_deleted", "Events deleted by retention.")` (no labels) with a comment that it counts events only. Extend `tests/unit/test_metrics_definitions.py`: the family is exported at `0` before any increment

## 4. Retention batch (SQL)

- [x] 4.1 Create `app/worker/retention.py` with `NON_TERMINAL_STATUSES`, the two statements of design D3 as `text()` constants with comments explaining lock-then-recheck, and `delete_batch(session, retention_days, batch_size) -> tuple[int, int]` (locked, deleted) that runs both statements and commits
- [x] 4.2 Unit test: `NON_TERMINAL_STATUSES` equals the `DeliveryStatus` values minus `succeeded`, `dead_letter` and `cancelled`
- [x] 4.3 Integration tests `tests/integration/test_retention.py` (seed helper that inserts an event with a given `received_at` and deliveries/attempts in given statuses) for "Expired events without unfinished deliveries are deleted": old succeeded event deleted with its deliveries and attempts (API `404` on both + no rows left); recent event kept; boundary; old event with a pending delivery kept; each non-terminal status keeps; each terminal status (and no delivery) deletes; kept event goes after cancel; endpoint status does not matter; project, endpoint and destination survive
- [x] 4.4 Same file, for "Retention deletes in bounded batches": a single `delete_batch` with size `2` deletes the two oldest of three; locked count is returned correctly
- [x] 4.5 Same file, for "Concurrent sweeps share the work": two sessions run statement 1 concurrently on ten expired events with batch size `5` and get disjoint id sets without blocking (use a short `lock_timeout` in the test so a wait fails fast instead of hanging)

## 5. Replay handshake

- [x] 5.1 `app/deliveries/service.py::replay`: lock the event row `FOR KEY SHARE OF events` in the first read, with a comment pointing to design D4 / `app/worker/retention.py`. `app/events/service.py`: update the comment above the duplicate retry loop to name retention as the concurrent deleter
- [x] 5.2 Integration tests in `tests/integration/test_retention.py` for "A replay racing with retention never reports a delivery that does not exist": (a) a session holds `FOR KEY SHARE` on `E` → `delete_batch` keeps `E`; then the replay's delivery is committed and the next batch still keeps `E`; (b) a session runs statement 1 on `E` and holds the lock → `POST /replay` runs as a task and blocks; commit the delete → replay answers `404` and no delivery references `E`; (c) replay of an already deleted event → `404`
- [x] 5.3 Run the existing replay tests (`test_replay_api.py`, `test_replay_dispatch.py`) unchanged: all green

## 6. Sweep loop in the worker

- [x] 6.1 `app/worker/retention.py`: `sweep(sessionmaker, settings, stop) -> int` (batches until a short batch or stop; `EVENTS_DELETED.inc()` after each commit; broad `except Exception` with a comment → `retention.failed` with `error_type` and `deleted_count`; `retention.completed` with `deleted_count` and `duration_ms`) and `run_retention(...)` (sweep, then wait the interval on the stop event) as in design D6
- [x] 6.2 Move `_wait_for_stop` to a helper both loops can import (e.g. `app/worker/timing.py`) without changing its behavior
- [x] 6.3 `app/worker/__main__.py::run`: move the existing loop body into `_dispatch_loop(...)` unchanged; run it and, when `retention_days` is not `0`, `run_retention(...)` in an `asyncio.TaskGroup`; otherwise log `retention.disabled`. `worker.stopping`, engine disposal and metrics-server shutdown stay after both tasks end
- [x] 6.4 Integration tests (`tests/integration/test_retention_worker.py`) for "Retention runs on a timer beside delivery dispatch": start-up sweep deletes an expired event and logs `retention.completed`; with 500 expired events and batch size `10`, a due delivery reaches `succeeded` before the sweep finishes, and all events are deleted eventually
- [x] 6.5 Same file, for "Retention can be disabled": `RETENTION_DAYS=0` → old event kept, one `retention.disabled`, no `retention.completed`
- [x] 6.6 Same file, for "Retention deletes in bounded batches" (worker level): five events, batch size `2` → all deleted, `deleted_count` `5`; failure after the first batch (patch `delete_batch` to raise `OSError` on the second call) → two deleted, three stored, `retention.failed` with `deleted_count` `2`
- [x] 6.7 Same file, for "Retention failures do not stop the worker": unreachable database at sweep time (the technique of `test_worker_recovery.py`) → one `retention.failed` `WARNING` with `error_type` and no host/user/password; the worker keeps running; once the database is back a delivery succeeds and the next sweep deletes
- [x] 6.8 Same file, for "Retention stops cleanly on shutdown": stop during the interval wait returns within 1 s; stop during a sweep of 1,000 events with batch size `1` returns within 1 s, leaves some events, and every remaining event has all its deliveries and attempts
- [x] 6.9 Run the existing worker tests (`test_worker_dispatch.py`, `test_worker_recovery.py`, `test_worker_logging.py`, `test_worker_metrics.py`, `tests/unit/test_worker.py`) unchanged: all green

## 7. Observability and security tests

- [x] 7.1 Tests for "Each sweep is logged and counted without data": one `retention.completed` with `deleted_count` `3` and a numeric `duration_ms`; `deleted_count` `0` when nothing is expired; the marker sweep (body, `X-Event-Id`, destination URL, event id, delivery id) finds nothing in the sweep's records
- [x] 7.2 Tests for "Deleted events are counted" (`tests/integration/test_worker_metrics.py` or `test_retention.py`, using `metrics_helpers.py`): `+4` for four deleted events with cascaded deliveries; `0` for kept events; `0` for a failed sweep; worker port serves `webhook_events_deleted_total 0.0` from the start
- [x] 7.3 Test for the `event-deduplication` scenario "Id of a deleted event is accepted again" in `tests/integration/test_ingest_dedup.py`: ingest with `X-Event-Id`, age the event, run `delete_batch`, ingest again → `202` with a new id and deliveries created
- [x] 7.4 Run the existing leak and logging tests (`test_log_secrets.py`, `test_metrics_secrets.py`, the `extra=` key guard test) unchanged: all green; the closed-label test still passes with the new unlabelled counter

## 8. Docs

- [x] 8.1 Write `docs/decisions/0014-retention.md` from the template (design D9), reflecting the answers to the Open Questions; add it to the ADR list in `docs/README.md` if one is kept there
- [x] 8.2 `docs/reliability.md`: new § Retention (the rule, the two statements, the lock-then-recheck reason, the replay handshake table, multiple workers, failure and shutdown behavior, kept-forever paused deliveries, dead-lettered events can no longer be replayed); in § Ingest idempotency note that a deleted event's id is free again
- [x] 8.3 `docs/data-model.md` § Deletion: retention deletes events via the cascade, no new index needed and why. `docs/security.md` § Data retention: final setting names, skip rule, provider-retry-window advice. `docs/observability.md`: the three log events, `deleted_count` in the field table, `webhook_events_deleted_total` in the metrics table
- [x] 8.4 `docs/architecture.md`: the worker runs two tasks (dispatch and retention). `docs/dev-environment.md`: the three settings replace `DEFAULT_RETENTION_DAYS`, and a demo recipe (age an event with `UPDATE events SET received_at = now() - interval '8 days'` in `psql`, restart the worker, see `retention.completed` and the counter). `docs/testing.md`: how retention tests age events and hold row locks in a second session

## 9. Quality gates

- [x] 9.1 Run `docker compose run --rm api ruff check . --fix` and `docker compose run --rm api ruff format .`: both clean, and the broad `except` carries a justified `noqa` (if Ruff flags it) with a comment
- [x] 9.2 Run the full `docker compose run --rm api pytest`: everything green, and every scenario of the six delta specs (`data-retention`, `app-configuration`, `metrics`, `structured-logging`, `replay`, `event-deduplication`) maps to a test from groups 2 to 7
- [x] 9.3 Confirm no schema change is needed: `docker compose run --rm api alembic check` reports no pending operations, and `EXPLAIN` of statement 1 on a database seeded with a few thousand events uses `ix_events_received_at_id` and the `deliveries` event index (note the plan in the design or ADR). Result: no pending operations and `ix_events_received_at_id` is used, but the deliveries check is a sequential scan, not the event index (see ADR-0014)
- [x] 9.4 OpenAPI check: `/openapi.json` is identical to the one on `main`
- [x] 9.5 Demo check with Compose: age two events in `psql` (one with a `succeeded` delivery, one with a `retry_scheduled` delivery to a disabled destination), `docker compose restart worker`, see `retention.completed` with `deleted_count` `1`, the first event `404` and the second still there, and `webhook_events_deleted_total 1.0` on `127.0.0.1:9100/metrics`
- [x] 9.6 Security check against the `docs/security.md` checklist: read the retention log lines from the demo by eye for ids, URLs and payloads
- [x] 9.7 Mark the change ✅ in `docs/roadmap.md` when archiving
