## Why

The system can capture events and knows where they should go (destinations + routes), but nothing
forwards them yet. This change closes the loop for the V1 demo: every accepted event becomes a
**delivery** per routed destination, and a separate **worker** process sends it — without ever
making the ingest request wait for a destination. It is also the first real use of PostgreSQL as
the job queue (ADR-0001): claiming with `FOR UPDATE SKIP LOCKED`, a lease, and two short
transactions around the outbound HTTP call.

## What Changes

- **Deliveries created at ingest.** `POST /ingest/{token}` inserts, in the same transaction as the
  event, one `pending` delivery for each destination that is linked to the endpoint **and**
  `active`. The `202` is still sent only after that commit; ingest never calls a destination.
  `max_attempts` is snapshotted from the destination onto the delivery.
- **Worker delivers.** `python -m app.worker` now, on each poll:
  1. claims due `pending` deliveries of `active` destinations with `FOR UPDATE SKIP LOCKED`, sets
     `processing` + a lease, increments `attempt_count` and records an `in_progress` attempt
     (TX1, committed before any network I/O);
  2. re-validates the destination URL with the shared `app/url_safety.py` (DNS + non-public IP
     rejection, honouring `ALLOW_PRIVATE_DESTINATIONS`) and decrypts the auth header, if any;
  3. sends `POST` with the original raw body and content type, idempotency headers
     (`Idempotency-Key`, `X-Webhook-Observatory-Event-Id/-Delivery-Id/-Attempt`), the destination's
     timeout, no redirects and no proxy env vars;
  4. records the attempt (outcome, HTTP status, duration, normalized error code, bounded response
     excerpt) and marks the delivery `succeeded` (2xx) or `dead_letter` (anything else) in TX2,
     guarded so a worker that lost its claim cannot overwrite the result.
  - Graceful shutdown: stop claiming on `SIGTERM`, let in-flight attempts finish.
- **Read API** (admin, under `/api/v1`):
  - `GET /deliveries` — cursor-paginated, newest first, filters `event_id`, `destination_id`, `status`.
  - `GET /deliveries/{delivery_id}`.
  - `GET /deliveries/{delivery_id}/attempts` — ordered by `attempt_number`.
  - `GET /events/{event_id}` gains a `deliveries` member (the event's deliveries).
- **New settings:** `WORKER_BATCH_SIZE` (default 10) and `LEASE_SECONDS` (default 60, must exceed
  the longest possible attempt).
- **Tables** `deliveries` and `delivery_attempts` (+ enums `delivery_status`, `attempt_outcome`),
  Alembic migration `0006`, created with the **full** state and outcome sets from
  `docs/data-model.md` so retries, cancel and replay need no enum or column changes later.
- **New ADR-0008**: claim/lease/fencing protocol for deliveries (two transactions around the HTTP
  call, lease, `attempt_count` guard).

Non-goals (explicitly out of scope):

- Retries, backoff + jitter, `Retry-After`, `retry_scheduled` transitions, lease-expiry reclaim and
  the `abandoned` outcome in practice, `POST /deliveries/{id}/cancel` → `add-retries-and-dead-letter`.
  The schema, enums and claim query are shaped so that change only adds behaviour.
- Replay (`is_replay` deliveries) → `add-replay` (the column exists, always `false` here).
- Closing the DNS-rebinding gap (connection pinning) → `pin-outbound-connections` (future).
- `LISTEN/NOTIFY` wake-up, structured JSON logs, metrics → `listen-notify-wakeup`, `add-structured-logging`, `add-metrics`.
- Forwarding the sender's original headers or query string; editing payloads; per-destination
  custom methods (always `POST`).

## Capabilities

### New Capabilities
- `deliveries`: delivery and attempt records, the read API (`GET /deliveries`, `GET /deliveries/{id}`,
  `GET /deliveries/{id}/attempts`) and their representations.
- `delivery-dispatch`: how the worker claims, sends and finishes deliveries — exclusive claim,
  disabled-destination pause, send-time URL validation, request shape (idempotency headers, auth
  header, no redirects, timeout), result recording (status, duration, bounded excerpt, error codes),
  `succeeded` / `dead_letter` outcomes, secret hygiene.

### Modified Capabilities
- `event-capture`: accepting a webhook also creates one `pending` delivery per active linked
  destination atomically with the event; ingest does not wait for destinations.
- `events`: event detail includes the event's `deliveries`.
- `worker-process`: an iteration now performs delivery work; shutdown lets in-flight attempts finish;
  a failing iteration (e.g. database down) does not stop the worker.
- `app-configuration`: new validated settings `WORKER_BATCH_SIZE` and `LEASE_SECONDS`.

## Impact

- Code: new `app/deliveries/{models,schemas,service,router}.py`; new `app/worker/{claim,sender,
  results}.py` and rework of `app/worker/__main__.py`; `app/events/service.py` (`store_event` inserts
  deliveries) and `app/events/{schemas,service}.py` (event detail `deliveries`); `app/config.py` (two
  settings); `app/api.py` (router); `migrations/env.py`; new migration
  `migrations/versions/2026_12_xx_0006_create_deliveries.py`.
- Infra: `compose.yaml` gives the worker a `stop_grace_period` longer than the longest attempt
  (Docker's default 10 s would kill in-flight sends). `.env.example`: `WORKER_CONCURRENCY` removed
  if Open Question 3 = A.
- Tests: unit tests for result classification / excerpt / headers (pure functions, respx for HTTPX);
  integration tests for ingest + deliveries, the read API, and the worker against the test DB with
  respx-mocked destinations, including two concurrent claimers.
- Docs: `docs/roadmap.md` (🟨 now, ✅ on archive); `docs/api.md` (deliveries section, event detail
  `deliveries`); `docs/reliability.md` (claim SQL as implemented in this change, what is deferred);
  `docs/domain.md` (`destination_rejected` also covers an unreadable auth header);
  `docs/data-model.md` (final columns, CHECKs, indexes); `docs/architecture.md` (worker module
  names); new `docs/decisions/0008-delivery-claim-and-lease.md`.
