## Context

After `add-destinations` the system has projects, ingest endpoints, events (raw body, redacted
headers/query), destinations (URL validated against SSRF, encrypted optional auth header,
`timeout_ms`, `max_attempts`, `active`/`disabled`) and routes (`endpoint_destinations`). Migrations
go up to `0005`. The worker process exists but only idles (`app/worker/__main__.py`: poll loop,
signal handling, `worker.started` / `worker.stopping`).

What already exists and is reused as-is:

- `app/url_safety.validate_destination_url(url, allow_private=, allowed_ports=)` — syntax rules,
  DNS resolution with a 3 s timeout, every resolved IP must pass `is_public_ip`
  (`is_global and not is_multicast and not is_reserved`, IPv4-mapped unwrapped). The
  multicast/NAT64 hole noticed during `add-destinations` was **already closed there** (unit tests
  cover `224.0.0.1`, `ff02::1`, `64:ff9b::7f00:1`), so the worker only has to call this function
  before every attempt. The remaining known gap is DNS rebinding between our lookup and HTTPX's
  own (ADR-0006 → `pin-outbound-connections`, future); nothing changes about it here.
- `app/crypto.decrypt_secret(bytes) -> str` (Fernet, ADR-0005), written for the worker.
- `app/pagination` (keyset, ADR-0007), the problem+json handler, the feature-module layout.
- `store_event` already runs the second ingest transaction with `FOR SHARE` on the endpoint.

The docs fix most of the shape: `docs/data-model.md` (`deliveries`, `delivery_attempts`, indexes),
`docs/reliability.md` (claim SQL, lease, finish guard, idempotency headers, result table),
`docs/domain.md` (state machine, rule 6 "disabled destinations pause"), `docs/api.md` (routes).
This design narrows them to what `deliver-events` needs while keeping the schema final.

## Goals / Non-Goals

**Goals:**
- Ingest stays fast and local: the event and its deliveries commit together; no outbound I/O.
- Two workers (or two tasks of one worker) can never send the same delivery concurrently.
- No database transaction (and no row lock, no pooled connection) is held during DNS or HTTP.
- Every attempt is recorded with outcome, status, duration and a bounded, safe excerpt.
- No secret (auth header value, URL, body) ends up in attempts, logs or API responses beyond what
  the destination itself echoes in the first 2 KB of its response.
- The tables, enums and claim query accept `add-retries-and-dead-letter` and `add-replay` without
  schema changes.

**Non-Goals:**
- Retries/backoff/`Retry-After`/`retry_scheduled` transitions, lease-expiry reclaim (and therefore
  the `abandoned` outcome in practice), cancel → `add-retries-and-dead-letter`.
- Replay → `add-replay`. DNS pinning → `pin-outbound-connections`. `LISTEN/NOTIFY` wake-up,
  JSON logs, metrics → later changes.

## Decisions

### D1. Why the deliveries are created inside the ingest transaction

Business rule 2: `202` only after the event **and its deliveries** commit. If deliveries were
created later (by the worker scanning new events, or after the commit), a crash in between would
leave an accepted event that is never forwarded — exactly the problem an outbox solves. Because the
`deliveries` table *is* the queue (ADR-0001), inserting rows in the same transaction makes "event
accepted" and "job enqueued" one atomic fact. Nothing outbound happens here: ingest only inserts
rows; the worker does the network work later.

`store_event` becomes (one transaction, after the body is fully read):

```sql
SELECT status FROM ingest_endpoints WHERE id = :endpoint_id FOR SHARE;      -- existing
INSERT INTO events (...) VALUES (...) RETURNING id, received_at;           -- existing
INSERT INTO deliveries (id, event_id, destination_id, status, max_attempts, next_attempt_at)
SELECT gen_random_uuid(), :event_id, d.id, 'pending', d.max_attempts, now()
FROM endpoint_destinations ed
JOIN destinations d ON d.id = ed.destination_id
WHERE ed.endpoint_id = :endpoint_id AND d.status = 'active'
FOR SHARE OF d;
COMMIT;
```

- `INSERT … SELECT` creates all deliveries in one round trip, whatever the number of routes.
- `max_attempts` is **snapshotted** (rule 5): later edits to the destination don't change this
  delivery. Unused in this change, read by `add-retries-and-dead-letter`.
- `next_attempt_at = now()`: `now()` is the transaction start time in PostgreSQL, so it equals the
  event's `received_at`; the delivery is due immediately.
- `FOR SHARE OF d` serialises with the destination `PATCH`, which locks the row `FOR UPDATE` (same
  pattern as endpoint revoke vs. ingest): once a "disable destination" request has returned, no new
  delivery for it is created. Shared locks don't conflict with each other, so concurrent ingests
  don't block each other. Without it, a delivery created concurrently with a disable would simply
  pause (rule 6) — harmless, but the strict rule is one clause away.
- `gen_random_uuid()` is built into PostgreSQL ≥ 13; ORM inserts elsewhere keep `uuid.uuid4`.
- No linked active destination → zero rows, nothing else changes. The `202` body is unchanged.

### D2. Schema and migration `0006`

Created complete (all enum values, all columns from `data-model.md`) so later changes add behaviour,
not DDL. Adding a value to a PostgreSQL enum later (`ALTER TYPE … ADD VALUE`) is possible but cannot
be used in the same transaction as the migration that adds it — creating the full set now avoids
that friction.

```sql
CREATE TYPE delivery_status AS ENUM
    ('pending', 'processing', 'retry_scheduled', 'succeeded', 'dead_letter', 'cancelled');
CREATE TYPE attempt_outcome AS ENUM
    ('in_progress', 'success', 'retryable_error', 'permanent_error', 'abandoned');

CREATE TABLE deliveries (
    id                 uuid PRIMARY KEY,
    event_id           uuid NOT NULL REFERENCES events (id) ON DELETE CASCADE,
    destination_id     uuid NOT NULL REFERENCES destinations (id),
    status             delivery_status NOT NULL DEFAULT 'pending',
    attempt_count      smallint NOT NULL DEFAULT 0,
    max_attempts       smallint NOT NULL,
    next_attempt_at    timestamptz NOT NULL DEFAULT now(),
    lease_expires_at   timestamptz NULL,
    last_error_code    varchar(80) NULL,
    dead_letter_reason varchar(40) NULL,
    is_replay          boolean NOT NULL DEFAULT false,
    created_at         timestamptz NOT NULL DEFAULT now(),
    updated_at         timestamptz NOT NULL DEFAULT now(),
    completed_at       timestamptz NULL,
    CONSTRAINT ck_deliveries_max_attempts_range   CHECK (max_attempts BETWEEN 1 AND 10),
    CONSTRAINT ck_deliveries_attempt_count_range  CHECK (attempt_count >= 0),
    CONSTRAINT ck_deliveries_lease_iff_processing
        CHECK ((status = 'processing') = (lease_expires_at IS NOT NULL)),
    CONSTRAINT ck_deliveries_completed_iff_terminal
        CHECK ((status IN ('succeeded', 'dead_letter', 'cancelled')) = (completed_at IS NOT NULL)),
    CONSTRAINT ck_deliveries_reason_iff_dead_letter
        CHECK ((status = 'dead_letter') = (dead_letter_reason IS NOT NULL))
);
-- Claim due work (retry_scheduled included now so the index is final).
CREATE INDEX ix_deliveries_due ON deliveries (next_attempt_at)
    WHERE status IN ('pending', 'retry_scheduled');
-- Keyset listing: unfiltered, by event, by destination (the last also indexes the FK).
CREATE INDEX ix_deliveries_created_at_id ON deliveries (created_at DESC, id DESC);
CREATE INDEX ix_deliveries_event_id_created_at_id
    ON deliveries (event_id, created_at DESC, id DESC);
CREATE INDEX ix_deliveries_destination_id_created_at_id
    ON deliveries (destination_id, created_at DESC, id DESC);
-- Rule 3: exactly one automatic delivery per (event, destination). Replays are exempt.
CREATE UNIQUE INDEX uq_deliveries_event_id_destination_id
    ON deliveries (event_id, destination_id) WHERE NOT is_replay;

CREATE TABLE delivery_attempts (
    id               uuid PRIMARY KEY,
    delivery_id      uuid NOT NULL REFERENCES deliveries (id) ON DELETE CASCADE,
    attempt_number   smallint NOT NULL,
    outcome          attempt_outcome NOT NULL DEFAULT 'in_progress',
    http_status      smallint NULL,
    error_code       varchar(80) NULL,
    error_message    varchar(200) NULL,
    response_excerpt text NULL,
    started_at       timestamptz NOT NULL DEFAULT now(),
    finished_at      timestamptz NULL,
    duration_ms      integer NULL,
    CONSTRAINT uq_delivery_attempts_delivery_id_attempt_number UNIQUE (delivery_id, attempt_number),
    CONSTRAINT ck_delivery_attempts_attempt_number_positive CHECK (attempt_number >= 1),
    CONSTRAINT ck_delivery_attempts_finished_iff_not_in_progress
        CHECK ((outcome = 'in_progress') = (finished_at IS NULL)),
    CONSTRAINT ck_delivery_attempts_duration_non_negative CHECK (duration_ms >= 0),
    CONSTRAINT ck_delivery_attempts_excerpt_length CHECK (char_length(response_excerpt) <= 2048)
);
```

- **CHECKs encode the state machine's invariants** (lease only while `processing`, `completed_at`
  only on terminal states, a reason only for `dead_letter`): a bug in the worker becomes an
  `IntegrityError` in tests instead of silently inconsistent rows.
- **The `(delivery_id, attempt_number)` unique constraint** is also a fence: two workers cannot both
  record attempt 1.
- `ix_deliveries_lease_expires_at` (partial, `processing`) from `data-model.md` is **not** created:
  only lease reclaim uses it (`add-retries-and-dead-letter` adds it, per "add indexes only when a
  query needs them"). The single `deliveries(event_id)` index from the doc is replaced by the
  composite listing index, which serves the same lookups.
- `ON DELETE CASCADE` from events (for retention); none from destinations (never deleted).
- Revision `0006`, `down_revision = "0005"`; downgrade drops both tables then both enum types;
  `migrations/env.py` imports `app.deliveries.models`.

### D3. The worker cycle: two short transactions around the network

```
TX1 (claim)  ──commit──▶  validate URL (DNS) ─▶ decrypt auth ─▶ HTTP POST ─▶  TX2 (finish)
   ~ms                         ≤ 3 s                          ≤ timeout_ms        ~ms
```

**Why never one transaction across the HTTP call.** A transaction holds a pooled connection and,
here, row locks. A destination that takes 10–30 s would keep both for that long: other workers'
claims would skip those rows (fine) but the pool would run dry after a handful of slow
destinations, and `VACUUM` cannot clean rows older than the oldest open transaction. Worse, the
result would only become visible at commit, so a crash mid-call would roll back the *record that we
tried* while the destination may have already processed the request. Two short transactions make
the claim durable before we act, and the result durable right after.

**TX1 — claim** (`app/worker/claim.py`):

```sql
WITH due AS (
    SELECT d.id
    FROM deliveries d
    JOIN destinations dst ON dst.id = d.destination_id AND dst.status = 'active'
    WHERE d.status = 'pending' AND d.next_attempt_at <= now()
    ORDER BY d.next_attempt_at, d.id
    LIMIT :batch_size
    FOR UPDATE OF d SKIP LOCKED
)
UPDATE deliveries d
SET status = 'processing',
    attempt_count = d.attempt_count + 1,
    lease_expires_at = now() + make_interval(secs => :lease_seconds),
    updated_at = now()
FROM due
WHERE d.id = due.id
RETURNING d.id, d.event_id, d.destination_id, d.attempt_count;
```

then, in the same transaction:

```sql
INSERT INTO delivery_attempts (id, delivery_id, attempt_number, outcome, started_at)
VALUES (…, :delivery_id, :attempt_count, 'in_progress', now());   -- one per claimed row
SELECT e.raw_body, e.content_type, dst.url, dst.timeout_ms,
       dst.auth_header_name, dst.auth_header_value_encrypted
FROM deliveries d JOIN events e ON … JOIN destinations dst ON …
WHERE d.id = ANY(:claimed_ids);
COMMIT;
```

- **`FOR UPDATE … SKIP LOCKED`** is what makes concurrent workers safe *and* fast. `FOR UPDATE`
  alone would make worker B wait on rows worker A is claiming, then re-check them and find them
  `processing` — correct but serialised. `SKIP LOCKED` tells B "ignore rows someone else has locked
  and take the next ones", so every worker gets a disjoint batch without waiting. After A commits,
  the rows are `processing` and no longer match `status = 'pending'` for anyone.
- **`FOR UPDATE OF d`** locks only the delivery rows, not the destination: a concurrent destination
  `PATCH` (disable) is not blocked by a claim.
- **The join on `dst.status = 'active'`** implements rule 6: deliveries of a disabled destination stay
  `pending` and are skipped until it is re-enabled. A destination disabled *after* the claim commits
  still gets that one in-flight attempt (the claim was legitimate when made).
- **The status condition is the only part that will change**: `add-retries-and-dead-letter` adds
  `OR d.status = 'retry_scheduled'` and the expired-lease branch from `reliability.md`.
- The send context (body, URL, auth ciphertext) is read inside TX1 so the worker holds a consistent
  snapshot; the event is immutable and the destination's *current* URL/auth are used — this is what
  later lets the operator "fix the URL → replay".

**Lease.** `lease_expires_at = now() + LEASE_SECONDS` records "worker X owns this until T". In this
change nothing reclaims an expired lease (see Open Question 2), but setting it now (a) satisfies the
CHECK, (b) makes the API show when a `processing` delivery looks stuck, and (c) means reclaim can be
added later without touching the claim. `LEASE_SECONDS` must exceed the longest possible attempt —
DNS (3 s) + max timeout (30 s) + TX2 margin — so the setting is validated `≥ 45` (default 60);
otherwise a slow but healthy attempt could be reclaimed while still running (double send).

**Between the transactions (no DB connection held):**

1. `validate_destination_url(url, allow_private=settings.allow_private_destinations,
   allowed_ports=settings.allowed_destination_ports)`. `UrlRejected` → no request is sent; result
   `url_rejected` (D5) with `error_message` = the reason code (e.g. `non_public_address`), never the
   URL or resolved IPs.
2. If the destination has an auth header, `decrypt_secret(ciphertext)`. `InvalidToken` (key changed)
   → no request; result `auth_header_unreadable`. The plaintext lives only in the outgoing headers
   dict of this one call.
3. Send (D4).

**TX2 — finish:**

```sql
UPDATE delivery_attempts
SET outcome = :outcome, http_status = :status, error_code = :code, error_message = :msg,
    response_excerpt = :excerpt, finished_at = now(), duration_ms = :duration
WHERE delivery_id = :id AND attempt_number = :n AND outcome = 'in_progress';

UPDATE deliveries
SET status = :new_status,             -- 'succeeded' | 'dead_letter'
    lease_expires_at = NULL, completed_at = now(), updated_at = now(),
    last_error_code = :code,           -- NULL on success
    dead_letter_reason = :reason       -- NULL on success
WHERE id = :id AND status = 'processing' AND attempt_count = :n;
COMMIT;
```

**Fencing with `attempt_count`.** If a worker stalls past its lease and (after
`add-retries-and-dead-letter`) another worker reclaims the delivery, `attempt_count` is incremented
by the new claim. The stale worker's `UPDATE … AND attempt_count = :n` then matches 0 rows: its
late result cannot overwrite the newer attempt. It logs `delivery.lease_lost` and discards the
delivery-level result; its own attempt row is still finished, for history. The guard costs nothing
now and makes the protocol correct before reclaim exists.

### D4. The outbound request (`app/worker/sender.py`)

One `httpx.AsyncClient` per worker process, created at startup and closed on shutdown:

```python
httpx.AsyncClient(follow_redirects=False, trust_env=False,
                  limits=httpx.Limits(max_connections=settings.worker_batch_size))
```

- `follow_redirects=False`: a redirect could point at an internal address that was never validated.
  A `3xx` is a permanent failure.
- `trust_env=False`: ignore `HTTP_PROXY`/`HTTPS_PROXY`/`NETRC` from the container environment.
- Per request: `timeout=httpx.Timeout(t, connect=min(5.0, t))` with `t = timeout_ms / 1000`, **and**
  the whole exchange wrapped in `asyncio.timeout(t)`. HTTPX timeouts are per operation (connect,
  each read…), so a destination dripping one byte every few seconds would never trip them; the outer
  deadline bounds the attempt, which the lease calculation relies on.
- Request: `POST <destination url>`, content = the event's raw bytes (never re-serialised). Headers:

| Header | Value |
|---|---|
| `Content-Type` | the event's stored content type; omitted when the event had none |
| `User-Agent` | `WebhookObservatory/<package version>` |
| `Idempotency-Key` | delivery id |
| `X-Webhook-Observatory-Event-Id` | event id |
| `X-Webhook-Observatory-Delivery-Id` | delivery id |
| `X-Webhook-Observatory-Attempt` | attempt number |
| `<auth_header_name>` | decrypted value, when configured |

  System headers are written after the auth header (defence in depth; `add-destinations` already
  forbids those names). The sender's original headers and query string are not forwarded.
- Response: read with `client.stream(...)`, iterating `aiter_bytes()` until 2048 bytes are collected,
  then close the stream — a huge or endless response body is never buffered. (Bytes are counted
  after content-decoding, so a gzip bomb is also cut at 2 KB of output.) The excerpt is decoded as
  UTF-8 with `errors="replace"`, NUL characters are replaced by U+FFFD (PostgreSQL `text` rejects
  `\x00`), and it is truncated to 2048 characters. An excerpt is stored for every response that has
  a status (2xx included); network errors have none.
- `duration_ms`: monotonic time from just before the request is sent until the excerpt is read or
  the error is raised. `null` when no request was sent (`url_rejected`, `auth_header_unreadable`).

### D5. Result classification (`app/worker/results.py`, pure functions)

| Result | `error_code` | Attempt `outcome` | Delivery |
|---|---|---|---|
| 2xx | — | `success` | `succeeded` |
| 408, 425, 429, 5xx | `http_<status>` | `retryable_error` | `dead_letter`, `retries_not_enabled` (Open Question 1; "(Q1)" below means the same) |
| other 1xx/3xx/4xx/≥ 600 | `http_<status>` | `permanent_error` | `dead_letter`, `non_retryable_response` |
| connect/read/write/pool timeout or outer deadline | `timeout` | `retryable_error` | `dead_letter` (Q1) |
| connection refused/reset, DNS failure inside HTTPX, TLS failure (`httpx.ConnectError`) | `connect_error` | `retryable_error` | `dead_letter` (Q1) |
| any other `httpx.RequestError` (e.g. `RemoteProtocolError`) | `request_error` | `retryable_error` | `dead_letter` (Q1) |
| `UrlRejected` at send time | `url_rejected` | `permanent_error` | `dead_letter`, `destination_rejected` |
| Auth header ciphertext cannot be decrypted | `auth_header_unreadable` | `permanent_error` | `dead_letter`, `destination_rejected` |

- The outcome column is **already accurate** (retryable vs permanent) even though this change never
  retries: `add-retries-and-dead-letter` then only changes the "retryable → delivery" mapping.
- `error_message` is a **fixed text per code** (e.g. `"Request timed out."`), plus the `UrlRejected`
  reason code for `url_rejected`. HTTPX exception strings are never stored: they contain the URL,
  which may embed a token (Slack-style webhook URLs).
- An unexpected exception in the worker's own code (bug) is logged with the delivery id only, and
  the delivery is left `processing` (the lease will cover it once reclaim exists) rather than
  guessing an outcome.
- `destination_rejected` is widened in `docs/domain.md` to "the destination cannot be sent to as
  configured (URL fails safety validation, or its auth header cannot be decrypted)".

### D6. Worker loop and concurrency

```python
async def run(settings, stop):
    async with httpx.AsyncClient(...) as client:
        while not stop.is_set():
            try:
                jobs = await claim_batch(sessionmaker, settings)      # TX1
            except (SQLAlchemyError, OSError):
                logger.warning("worker.claim_failed")                 # DB down: wait, retry
                jobs = []
            if jobs:
                await asyncio.gather(*(process(job) for job in jobs)) # each: validate, send, TX2
            if len(jobs) < settings.worker_batch_size:
                await wait_for_stop_or(settings.worker_poll_interval_seconds)
```

- A full batch means there is probably more work, so the loop claims again immediately; otherwise
  it waits the poll interval (interruptible by the stop event, as today).
- `process` never raises: each job finishes its own TX2, and a TX2 failure (database down) is
  logged; the delivery stays `processing` (see Risks).
- **Shutdown**: the stop event ends the loop *after* the current `gather` — in-flight attempts finish
  and record their result; nothing new is claimed. The longest wait is one attempt
  (≤ 3 s + 30 s + TX2), so `compose.yaml` sets `stop_grace_period: 45s` on the worker (Docker's
  default 10 s would `SIGKILL` mid-attempt).
- Several workers (`docker compose up --scale worker=3`) and the tasks inside one worker are all
  just concurrent claimers; `SKIP LOCKED` treats them the same.
- See Open Question 3 for the alternative "continuous slots" model.

### D7. Read API (`app/deliveries/`)

- `GET /api/v1/deliveries` — filters `event_id`, `destination_id` (UUIDs; unknown → empty list),
  `status` (one of the six values; anything else `422`); keyset on `(created_at, id)` newest first,
  served by the three listing indexes.
- `GET /api/v1/deliveries/{delivery_id}` — `404` / `422` as everywhere.
- `GET /api/v1/deliveries/{delivery_id}/attempts` — `{"items": [...]}` ordered by `attempt_number`,
  **not paginated**: a delivery has at most `max_attempts ≤ 10` attempts (replays are new
  deliveries), so the list is bounded by construction. Unknown delivery → `404`.
- Delivery representation: `id`, `event_id`, `destination_id`, `status`, `attempt_count`,
  `max_attempts`, `next_attempt_at`, `lease_expires_at`, `last_error_code`, `dead_letter_reason`,
  `is_replay`, `created_at`, `updated_at`, `completed_at`.
- Attempt representation: `id`, `delivery_id`, `attempt_number`, `outcome`, `http_status`,
  `error_code`, `error_message`, `response_excerpt`, `started_at`, `finished_at`, `duration_ms`.
  The request headers are never stored, so the auth header value cannot leak through attempts.
- Event detail: `deliveries` = all deliveries of the event in the delivery representation, oldest
  first (Open Question 4).
- All routers are included in `api_router`, so the admin dependency applies by construction.

### D8. Settings

| Setting | Type / default | Validation |
|---|---|---|
| `WORKER_BATCH_SIZE` | `int = 10` | 1–100 |
| `LEASE_SECONDS` | `int = 60` | ≥ 45 (> 3 s DNS + 30 s max timeout + margin) |

Both are already in `.env.example`. `WORKER_CONCURRENCY` is removed from `.env.example` if Open
Question 3 = A. `RETRY_BASE_DELAY_SECONDS` / `RETRY_MAX_DELAY_SECONDS` stay listed (ignored) for
`add-retries-and-dead-letter`.

### D9. Logging

Worker log lines carry ids and codes only: `delivery.succeeded delivery_id=… attempt=…
http_status=… duration_ms=…`, `delivery.dead_lettered delivery_id=… reason=… error_code=…`,
`delivery.lease_lost delivery_id=… attempt=…`, `worker.claim_failed`, `worker.finish_failed
delivery_id=…`. Never the URL, headers, body, excerpt, auth header or exception text from HTTPX.
HTTPX/httpcore loggers stay at `WARNING` (at `DEBUG` they log request lines including the URL).

### D10. ADR-0008: delivery claim, lease and fencing

ADR-0001 chose "Postgres as the queue"; it does not record *how* a claim is made safe. ADR-0008
records the protocol decided here: two short transactions around the network call, `FOR UPDATE …
SKIP LOCKED` claim, lease length rule (`LEASE_SECONDS` > longest attempt), `attempt_count` as fencing
token in the finish `UPDATE`, attempt row inserted at claim time. Alternatives recorded: one long
transaction (rejected: D3), advisory locks (rejected: not durable across crashes, invisible in the
data), a `claimed_by` worker id without lease (rejected: no recovery from dead workers).

## Risks / Trade-offs

- [A worker crash (or DB outage before TX2) leaves a delivery `processing` forever in this change]
  → visible via `GET /deliveries?status=processing` and `lease_expires_at` in the past; fixed by
  lease reclaim in `add-retries-and-dead-letter` (Open Question 2). The destination may or may not
  have received it — at-least-once (ADR-0002) is only complete with reclaim.
- [No retries: a single transient 503 dead-letters a delivery] → intended for this slice; the
  attempt outcome is already `retryable_error`, so the next change only changes the mapping.
- [DNS rebinding between our check and HTTPX's resolution] → documented gap (ADR-0006);
  `pin-outbound-connections` later.
- [Response excerpt may contain data the destination echoes back (even secrets the destination
  chose to return)] → capped at 2 KB, only visible through the admin API; we never store our own
  request headers.
- [Polling latency up to `WORKER_POLL_INTERVAL_SECONDS` (1 s) and a small steady query load]
  → accepted in ADR-0001; the partial `ix_deliveries_due` index keeps the empty poll cheap.
- [`FOR SHARE OF d` in ingest briefly waits for a destination `PATCH` in progress] → the PATCH holds
  its lock only for the UPDATE (DNS validation happens before the lock), so the wait is milliseconds.
- [Bodies up to 1 MiB × batch 10 held in memory per worker] → ≤ ~10 MiB, acceptable.
- [Tests depending on timing] → concurrency is tested deterministically: one session claims and
  keeps its transaction open while a second session claims; then `asyncio.gather` of many claimers
  checks that the union is complete and disjoint.

## Migration Plan

1. `docker compose run --rm api alembic upgrade head` creates both enums, both tables and indexes
   (`0006`). No data migration: existing events have no deliveries (they were accepted before
   delivery existed and are not back-filled).
2. `docker compose up -d --build` restarts `api` (ingest creates deliveries) and `worker` (delivers).
3. Rollback: stop the worker, `alembic downgrade -1` (drops tables and types), revert code.

## Open Questions

Each has a recommendation; specs and tasks assume the recommended option. Task 1.1 confirms them.

**Resolved (2026-12-04):** the developer approved the recommended option for all four questions
(Q1 B `retries_not_enabled`, Q2 A defer reclaim, Q3 A batch + gather, Q4 A add `deliveries` to event detail).
The options are kept below for reference.

1. **What happens to a delivery whose attempt fails with a retryable error (5xx, 408/425/429,
   timeout, connection error) in this change, where retries don't exist yet?**
   - A. `dead_letter` with `dead_letter_reason = max_attempts_exhausted`, documenting that the
     effective limit is one attempt until `add-retries-and-dead-letter`. No new reason value, but the
     data reads "exhausted" with `attempt_count = 1` and `max_attempts = 5`, which is misleading in
     the demo and in old rows forever.
   - B. `dead_letter` with a new reason `retries_not_enabled`, produced only by this change's code
     and never again once retries exist — **recommended**: the stored data stays truthful forever
     (`dead_letter_reason` is `varchar`, so no enum to migrate), and the attempt outcome
     (`retryable_error`) already records the real classification.
   - C. Treat every failure as permanent (`permanent_error` / `non_retryable_response`) for now.
     Simplest code, but loses the retryable/permanent distinction in history and means rewriting
     the classification next change.
2. **Lease expiry reclaim (worker crashed mid-attempt) in this change?**
   - A. Not in this change — **recommended**: the roadmap puts reclaim, `abandoned` and the
     last-attempt edge case together in `add-retries-and-dead-letter`, where they are tested with the
     retry logic they interact with. The lease is still set and the finish is already fenced, so
     adding reclaim later is one extra `OR` branch + one small `UPDATE`. Cost: a crashed worker leaves
     a visible stuck `processing` delivery until then (demo risk only).
   - B. Add a minimal reclaim now (expired `processing` → claimed again, previous attempt
     `abandoned`). More robust immediately, but pulls half of the next change in and splits its
     tests across two changes.
3. **Concurrency model inside one worker.**
   - A. Claim up to `WORKER_BATCH_SIZE`, send them all concurrently (`asyncio.gather`), wait for the
     whole batch, then claim again — **recommended**: easiest to read and test, one knob
     (`WORKER_BATCH_SIZE` is the concurrency), every claimed delivery starts immediately so leases are
     never wasted. Cost: one slow destination (up to 30 s) delays the next batch; at this scale, and
     with `--scale worker=N`, that's acceptable. `WORKER_CONCURRENCY` is removed from `.env.example`.
   - B. Continuous slots: keep up to `WORKER_CONCURRENCY` tasks running and claim only as many rows
     as free slots, as tasks finish. Better throughput with mixed-speed destinations, but more moving
     parts (task set, semaphore, shutdown draining) for a learning project.
4. **Event detail `deliveries` member.**
   - A. Add it now: `GET /events/{id}` includes all of the event's deliveries (delivery
     representation, oldest first) — **recommended**: `docs/api.md` promises it with this change, and
     it is the natural view for the demo ("this webhook → these deliveries"). Bounded in practice by
     the number of routes (+ replays later).
   - B. Leave event detail unchanged; clients use `GET /deliveries?event_id=…`. Smaller change, one
     fewer modified spec.
