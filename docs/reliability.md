# Reliability: queue, leases, retries, idempotency

## Delivery guarantee: at-least-once

A delivery may be sent more than once. Example: the destination processes the request, but the
connection drops before we read the response — we must retry because we can't know. We therefore
promise **at-least-once** and give destinations what they need to deduplicate. See ADR-0002.

Headers sent on every attempt:

| Header | Value |
|---|---|
| `Idempotency-Key` | delivery id (stable across retries of the same delivery) |
| `X-Webhook-Observatory-Event-Id` | original event id |
| `X-Webhook-Observatory-Delivery-Id` | delivery id |
| `X-Webhook-Observatory-Attempt` | attempt number |
| `Content-Type` | original content type |
| `User-Agent` | `WebhookObservatory/<version>` |
| configured auth header | decrypted value, if set |

A replay is a **new** delivery, so it gets a new `Idempotency-Key` on purpose (the operator wants it
processed again). Consumers that want per-event dedup can use the event id header.

## PostgreSQL as the queue

### Recover and claim (TX1)

First, deliveries whose lease expired are taken back (ADR-0009). The owner died, stalled or could
not write its result, so the attempt is marked `abandoned` and the delivery goes back to the queue,
or to `dead_letter` if that was its last attempt:

```sql
WITH expired AS (
    SELECT d.id, d.attempt_count, (d.attempt_count >= d.max_attempts) AS exhausted
    FROM deliveries d
    WHERE d.status = 'processing' AND d.lease_expires_at < now()
    FOR UPDATE SKIP LOCKED
),
abandoned AS (
    UPDATE delivery_attempts a
    SET outcome = 'abandoned', finished_at = now(), error_code = 'lease_expired', ...
    FROM expired e
    WHERE a.delivery_id = e.id AND a.attempt_number = e.attempt_count AND a.outcome = 'in_progress'
)
UPDATE deliveries d
SET status = CASE WHEN e.exhausted THEN 'dead_letter' ELSE 'retry_scheduled' END, ...
FROM expired e
WHERE d.id = e.id;
```

Then, in the same transaction, due work is claimed:

```sql
WITH due AS (
    SELECT d.id
    FROM deliveries d
    JOIN destinations dst ON dst.id = d.destination_id AND dst.status = 'active'
    WHERE d.status IN ('pending', 'retry_scheduled') AND d.next_attempt_at <= now()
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
RETURNING d.id, d.attempt_count, d.max_attempts;
```

and the new attempt row is inserted (`in_progress`, `attempt_number = attempt_count`).

Why it works: `FOR UPDATE … SKIP LOCKED` lets many workers poll concurrently, each locking different
rows, without blocking each other. The status change + lease make the claim visible after commit.

### Lease

- `lease_seconds` = destination timeout + margin (default `LEASE_SECONDS=60`, validated `>= 45`: 3 s DNS
  check + 30 s maximum destination timeout + margin, so a healthy slow attempt is never reclaimed).
- The whole HTTP exchange is bounded by the destination's `timeout_ms` (an outer `asyncio.timeout`
  on top of HTTPX's per-operation timeouts, so a destination dripping bytes cannot stretch an
  attempt); connecting is limited to 5 s.
- If a worker crashes mid-attempt, the lease expires and the next poll of any worker recovers the
  delivery. The crashed attempt counts towards `max_attempts` (it may have reached the destination).
- Recovery ignores the destination's status: a disabled destination's delivery becomes
  `retry_scheduled` and pauses there (and can be cancelled).

### Finish (TX2)

```sql
-- 1. the delivery, fenced
UPDATE deliveries
SET status = :new_status, next_attempt_at = now() + :delay, lease_expires_at = NULL, ...
WHERE id = :id AND status = 'processing' AND attempt_count = :claimed_attempt;

-- 2. its own attempt, even if the fence failed
UPDATE delivery_attempts
SET outcome = :outcome, ...
WHERE delivery_id = :id AND attempt_number = :claimed_attempt
  AND outcome IN ('in_progress', 'abandoned');
```

If the first updates 0 rows, the lease was lost: log a warning and leave the delivery alone. The
attempt still gets its real outcome, replacing `abandoned`, which explains a duplicate at the
destination. Every writer locks the delivery before the attempt, so they cannot deadlock.

### Rule: no transaction across the network

TX1 commits **before** the HTTP request and TX2 starts **after** it. Holding a transaction (and row
locks) during a 10-second HTTP call would block other workers and exhaust connections.

## Classifying results

`app/worker/results.py` says what happened in an attempt; `app/worker/retry.py` decides what happens
to the delivery next. Both are pure functions. Error messages stored on attempts are fixed texts per
code: HTTPX exception text contains the URL and is never stored or logged.

| Result | Classification | Action |
|---|---|---|
| 2xx | success | `succeeded` |
| 3xx | permanent | `dead_letter` (`non_retryable_response`); redirects are not followed |
| 408, 425, 429 | retryable | respect `Retry-After` if valid |
| other 4xx | permanent | `dead_letter` (`non_retryable_response`) |
| 5xx | retryable | respect `Retry-After` if valid |
| timeout, connection or transport error | retryable | |
| host cannot be resolved at send time (`dns_error`) | retryable | no request is sent for that attempt |
| URL rejected by safety check, or auth header cannot be decrypted | permanent | `dead_letter` (`destination_rejected`) |

Retryable + attempts left → `retry_scheduled`. Retryable + no attempts left → `dead_letter`
(`max_attempts_exhausted`). The limit is the delivery's own `max_attempts` snapshot.

## Backoff

```
delay = min(MAX_DELAY, BASE_DELAY * 2^(n-1))
delay = max(delay, min(retry_after, MAX_DELAY))   # only with a valid Retry-After
delay += random.uniform(0, 0.2 * delay)           # jitter, on top
next_attempt_at = now() + delay                   # database clock
```

`n` = number of the attempt that just failed. Defaults: `RETRY_BASE_DELAY_SECONDS=5`,
`RETRY_MAX_DELAY_SECONDS=900`, `max_attempts=5`, `timeout=10s`. With 5 attempts: ~5 s, ~10 s, ~20 s,
~40 s between tries. Jitter prevents many failed deliveries from retrying at exactly the same
moment. `Retry-After` is seconds or an HTTP-date; it is capped because a third party chooses it.

## Ingest idempotency (deduplication)

See ADR-0011.

- Optional per endpoint: `event_id_header` (e.g. `X-Event-Id`, `Webhook-Id`).
- A usable id is that header appearing exactly once, with 1–255 characters after trimming spaces and
  tabs. It is case-sensitive. Otherwise the request is stored without an id: **when in doubt, store**.
- Ids are unique per endpoint, enforced by the partial unique index on
  `(external_event_id, endpoint_id)`.
- `INSERT … ON CONFLICT DO NOTHING RETURNING`; on conflict, read the stored event and answer `200`
  with `event_id`, `status: duplicate` and its `received_at`. No new event, no deliveries.
- First one wins: bodies are not compared.
- Only committed events count: after a `401`, `413` or `5xx`, the provider's retry is stored.
- Two requests with one id at once: the second waits for the first's transaction. Commit → it is a
  duplicate; rollback → it stores the event. Other ids do not wait.
- An id is remembered as long as its event is stored. Once [retention](#retention) deletes
  the event, the same id is accepted as a new event.
- A duplicate of an event whose delivery is `dead_letter` creates no delivery: use replay.
- Changing or clearing the setting rewrites no event. Events stored without an id never match; ids
  read under an earlier header name still do.
- No body-similarity dedup. Not every provider sends a unique id.

## Retention

See ADR-0014. The worker deletes expired events in its own task, beside the dispatch loop: once at
start-up, then `RETENTION_INTERVAL_SECONDS` after each sweep ends. `RETENTION_DAYS=0` turns it off.

An event is **deleted** when `received_at` is more than `RETENTION_DAYS` days before the database's
`now()` and none of its deliveries is `pending`, `processing` or `retry_scheduled`. Its deliveries
and attempts go with it (`ON DELETE CASCADE`). A sweep repeats this transaction until a batch locks
fewer than `RETENTION_BATCH_SIZE` rows:

```sql
-- 1. Lock the oldest candidates. Rows another transaction holds are skipped.
SELECT e.id FROM events e
WHERE e.received_at < now() - make_interval(days => :days)
  AND NOT EXISTS (SELECT 1 FROM deliveries d WHERE d.event_id = e.id
                  AND d.status IN ('pending', 'processing', 'retry_scheduled'))
ORDER BY e.received_at, e.id LIMIT :batch FOR UPDATE OF e SKIP LOCKED;
-- 2. Delete them, checking again.
DELETE FROM events e WHERE e.id = ANY(:ids) AND NOT EXISTS (...) RETURNING e.id;
COMMIT;
```

Why two statements: under `READ COMMITTED` a statement sees the data as of its start, so a replay
committed while the first one runs can be invisible to it. Once the rows are locked no new delivery
can reference them (the foreign key check needs a lock that conflicts with `FOR UPDATE`), and the
second statement, with a newer snapshot, is final.

Replay reads the event `FOR KEY SHARE`:

| Order | What happens |
|---|---|
| Replay locks the event first | The sweep skips it. A later sweep sees the `pending` delivery and keeps the event |
| Sweep locks the event first | Replay waits; after the commit it finds no row and answers `404` |

- **Several workers:** `SKIP LOCKED` gives each a different set; no leader election.
- **Failure:** logged as `retention.failed`; delivery goes on and the next interval tries again.
  Committed batches stay deleted.
- **Shutdown:** the batch in progress commits, no further batch starts, the wait ends at once.
- **Kept for ever:** a delivery paused on a disabled destination keeps its event. Cancel it to let
  the event expire.
- **Gone:** a dead-lettered event past retention can no longer be replayed.

## Replay

`POST /api/v1/events/{event_id}/replay` with a `destination_id` from the same project:

- creates a delivery with `is_replay = true`, `status = pending`, `next_attempt_at = now()` and
  `max_attempts` copied from the destination **now**, then answers `201`;
- uses the original stored body and content type (edited payloads are a possible future change);
- works for any destination of the project, linked or not, as long as it is `active`, whatever the
  endpoint's status or the state of earlier deliveries;
- does not modify the event or earlier deliveries;
- is **not idempotent**: two requests are two deliveries with two `Idempotency-Key`s. A consumer
  that must process an event once deduplicates on `X-Webhook-Observatory-Event-Id` (and will then
  ignore replays too).

The API only inserts the row. The worker treats it like any delivery, so it uses the destination's
URL, auth header and timeout as they are when it sends ("fix the URL, then replay"). The URL is not
checked at request time (no DNS inside a transaction): an unsafe one ends `dead_letter` /
`destination_rejected` without a request.

The destination row is read `FOR SHARE`, the same lock ingest takes. A concurrent disable
(`FOR UPDATE`) is therefore serialised with the replay: either the delivery is created and then
pauses, or the replay waits and answers `409`.

Errors: unknown event `404`; unknown or other-project destination `422`; disabled destination `409`.

## Cancel

Only `pending` or `retry_scheduled` deliveries can be cancelled (`409` otherwise; cancelling a
`cancelled` one is a `200` no-op). A `processing` delivery can't be cancelled mid-flight; cancel it
after it returns to `retry_scheduled`. The row is locked (`FOR UPDATE`), so a cancel and a claim
cannot both win.

## Failure scenarios to test

| Scenario | Expected |
|---|---|
| Worker killed during HTTP call | lease expires, attempt marked `abandoned`, delivery recovered and claimed again |
| Two workers poll at once | each delivery claimed by exactly one |
| DB down during ingest | `5xx`, nothing accepted |
| DB down in worker | worker logs, backs off, resumes; no lost deliveries |
| Destination timeout | `retryable_error`, `error_code=timeout` |
| Destination 429 with `Retry-After: 120` | next attempt ≥ 120 s later |
| Destination accepts but closes connection | retried (duplicate possible — at-least-once) |
| Stale worker finishes after reclaim | its TX2 updates 0 rows |
