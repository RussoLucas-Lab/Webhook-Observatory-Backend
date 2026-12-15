# Roadmap → OpenSpec changes

Each row is one OpenSpec change. Use the name as-is in `/opsx:propose <name>`. The bullets are the
seed for the proposal; the acceptance criteria become spec scenarios. Keep each change demoable.

Status legend: ⬜ not started · 🟨 in progress · ✅ archived

## Phase 0 — foundation

### ✅ `bootstrap-project`
- uv project (`pyproject.toml`, Python 3.13), Ruff, pytest config.
- FastAPI app factory, settings, async engine/session, problem+json handler, `GET /health`.
- Alembic configured (async), empty initial migration.
- Dockerfile + `compose.yaml` (`db`, `api`, `worker` placeholder, `httpbin`), `.env.example`, test DB init script.
- GitHub Actions: lint + tests with Postgres service.
- README with "run locally".
- **Accept:** `docker compose up` → `/health` returns `200` with DB reachable; CI green.

## Phase 1 — MVP: capture and inspect

### ✅ `add-admin-auth-and-projects`
- Bearer admin API key on `/api/v1`. Projects create/list/get/patch. Cursor pagination helper.
- **Accept:** no/invalid key → `401` problem+json; create → `201`; unknown id → `404`; list paginates stably.

### ✅ `add-ingest-endpoints`
- Endpoints create/list/get/patch/revoke. Token generation, SHA-256 hash, prefix; token + `ingest_url` shown once.
- **Accept:** token never returned after create; DB stores only the hash; revoke is final; disable is reversible.

### ✅ `capture-events`
- `POST /ingest/{token}`: lookup, size limit (header + streaming), raw body, header/query redaction, source IP.
- `GET /events` (filters + cursor), `GET /events/{id}`, `GET /events/{id}/body`.
- **Accept:** `202` with event id after commit; `413` over limit; unknown/disabled/revoked → identical `404`;
  sensitive headers stored as `[REDACTED]`; non-JSON bodies stored byte-exact.

**🎯 MVP demo:** create endpoint → send webhook → inspect it.

## Phase 2 — V1: deliveries (demo-ready)

### ✅ `add-destinations`
- Destinations CRUD, URL safety validation (shared module), encrypted optional auth header.
- Link/unlink endpoint ↔ destination (same project only).
- **Accept:** private/loopback/metadata IPs rejected (unless dev flag); userinfo/scheme/port rejected;
  auth value never returned; cross-project link → `422`.

### ✅ `deliver-events`
- Ingest creates one `pending` delivery per active linked destination in the same transaction.
- Worker process: poll, claim with `SKIP LOCKED` + lease, send with HTTPX (timeout, no redirects,
  idempotency headers), record attempt, mark `succeeded` or `dead_letter` (no retries yet).
- `GET /deliveries`, `GET /deliveries/{id}`, `GET /deliveries/{id}/attempts`.
- **Accept:** ingest doesn't wait for destinations; two workers never claim the same delivery;
  attempts record status/duration/excerpt; disabled destinations' deliveries are not claimed.

### ✅ `add-retries-and-dead-letter`
- Result classification, exponential backoff + jitter, `Retry-After`, `retry_scheduled`,
  `dead_letter` with reasons, lease expiry → `abandoned` + reclaim, cancel endpoint.
- **Accept:** see the failure table in reliability.md.

### ✅ `add-replay`
- `POST /events/{id}/replay` → new delivery (`is_replay`), original payload.
- **Accept:** original event and deliveries unchanged; new delivery runs through the normal worker path.

**🎯 V1 demo:** the scenario in product.md (fail → retries → dead letter → fix URL → replay → success).

### ✅ `verify-signatures`
    - Per-endpoint encrypted HMAC secret + header; verify over raw bytes; `401` on mismatch.

### ✅ `deduplicate-events`
- Per-endpoint `event_id_header`; partial unique index; `200 duplicate` response with existing id.

## Phase 3 — operation

### ✅ `add-structured-logging`
- JSON logs, `request_id` middleware, worker context binding, log events listed in observability.md.

### ✅ `add-metrics`
- `/metrics` with the metric set in observability.md.

### ✅ `add-retention`
- Periodic cleanup in the worker; configurable days; skips events with non-terminal deliveries.

### ✅ `polish-docs-and-demo`
- README with architecture diagram, curl/Bruno collection, screenshots/GIF of the demo, ADRs reviewed.

### ✅ `document-error-responses`
- From `docs/FRONTEND_READINESS.md`: OpenAPI declares the real problem+json error bodies
  (`ProblemDetail`, `ValidationProblemDetail`) on every operation. Status: implemented, pending archive.

### ✅ `delivery-stats`
- From `docs/FRONTEND_READINESS.md`: admin-only `GET /api/v1/stats/overview` and `/timeseries`
  (counts, success rate, retries, latency) aggregated in PostgreSQL.
- **Accept:** see the scenarios of the `delivery-stats` spec.

### ✅ `event-delivery-summary`
- From `docs/FRONTEND_READINESS.md`: `delivery_summary` (counts per status and `overall_status`) on
  event list items and detail, plus the `delivery_status` list filter.
- **Accept:** see the scenarios of the `events` spec; a list request runs one query.

## Phase 4 — before a public deployment

### ✅ `limit-request-body`
- Request bodies outside ingest are limited to `MAX_REQUEST_BODY_BYTES` (64 KiB by default).
- **Accept:** see the scenarios of the `request-limits` spec.

### ✅ `add-read-only-access`
- Optional `READONLY_API_KEY` that can only `GET`; `GET /api/v1/access` tells a client what its key allows.
- **Accept:** see the scenarios of the `admin-auth` spec.

### 🟨 `add-demo-mode`
- `DEMO_MODE`: seeded history, `POST /demo/webhooks` with three scenarios, rate limits, and
  `python -m app.demo` to run everything in one container ([deployment.md](deployment.md)).
- **Accept:** see the scenarios of the `demo-mode` spec.

## Possible future changes (learning)

- `add-error-codes` — machine-readable `code` member on problem bodies.
- `authenticate-before-body` — check the admin key before the request body is read.

- `dispatch-with-redis-streams` — Redis Streams as a wake-up channel; Postgres stays the source of truth.
- `add-opentelemetry` — traces from ingest to attempt.
- `pin-outbound-connections` — close the DNS-rebinding gap.
- `add-rate-limiting` — per endpoint / per IP.
- `support-provider-signatures` — Stripe/GitHub schemes, timestamp tolerance.
- `replay-with-edited-payload`, `add-audit-log`, `listen-notify-wakeup` (lower polling latency).

Update the status emoji when a change is proposed (🟨) and archived (✅).
