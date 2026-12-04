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

### Claim (TX1)

> **Implemented in `deliver-events`:** the `status = 'pending'` branch only (no `retry_scheduled`,
> no expired-lease branch), with the attempt row inserted at claim time. The SQL below is the target
> `add-retries-and-dead-letter` extends it to; the fencing in TX2 and the lease are already in
> place. See ADR-0008. Until then a retryable failure ends the delivery as `dead_letter` with reason
> `retries_not_enabled` (the attempt outcome is already `retryable_error`).

```sql
WITH due AS (
    SELECT d.id
    FROM deliveries d
    JOIN destinations dst ON dst.id = d.destination_id AND dst.status = 'active'
    WHERE (d.status IN ('pending', 'retry_scheduled') AND d.next_attempt_at <= now())
       OR (d.status = 'processing' AND d.lease_expires_at < now())
    ORDER BY d.next_attempt_at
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
RETURNING d.*;
```

In the same transaction:

- mark any previous attempt still `in_progress` for these deliveries as `abandoned`
  (that's a worker that died or lost its lease);
- insert the new attempt row (`in_progress`, `attempt_number = attempt_count`).

Why it works: `FOR UPDATE … SKIP LOCKED` lets many workers poll concurrently, each locking different
rows, without blocking each other. The status change + lease make the claim visible after commit.

### Lease

- `lease_seconds` = destination timeout + margin (default `LEASE_SECONDS=60`, validated `>= 45`: 3 s DNS
  check + 30 s maximum destination timeout + margin, so a healthy slow attempt is never reclaimed).
- The whole HTTP exchange is bounded by the destination's `timeout_ms` (an outer `asyncio.timeout`
  on top of HTTPX's per-operation timeouts, so a destination dripping bytes cannot stretch an
  attempt); connecting is limited to 5 s.
- If a worker crashes mid-attempt, the lease expires and another worker reclaims the delivery.
  The crashed attempt counts towards `max_attempts` (it may have reached the destination).
- Edge case: if the expired lease belonged to the **last** allowed attempt
  (`attempt_count >= max_attempts`), don't reclaim it — a small `UPDATE` run before each claim moves
  it to `dead_letter` (`max_attempts_exhausted`) and marks the attempt `abandoned`.

### Finish (TX2)

```sql
UPDATE deliveries
SET status = :new_status, next_attempt_at = :next, lease_expires_at = NULL, ...
WHERE id = :id AND status = 'processing' AND attempt_count = :claimed_attempt;
```

If it updates 0 rows, the lease was lost and someone else owns the delivery: log a warning and
discard the result (the attempt row is still finished for history).

### Rule: no transaction across the network

TX1 commits **before** the HTTP request and TX2 starts **after** it. Holding a transaction (and row
locks) during a 10-second HTTP call would block other workers and exhaust connections.

## Classifying results

Implemented in `app/worker/results.py` (the doc below names `retry.py` for the retry decision, which
arrives with `add-retries-and-dead-letter`). Error messages stored on attempts are fixed texts per
code: HTTPX exception text contains the URL and is never stored or logged.

| Result | Classification | Action |
|---|---|---|
| 2xx | success | `succeeded` |
| 3xx | permanent | `dead_letter` (`non_retryable_response`); redirects are not followed |
| 400, 401, 403, 404, 405, 410, 413, 422 | permanent | `dead_letter` |
| 408, 425, 429 | retryable | respect `Retry-After` if valid |
| other 4xx | permanent | `dead_letter` |
| 5xx | retryable | |
| timeout, connection error, DNS failure | retryable | |
| URL rejected by safety check, or auth header cannot be decrypted | permanent | `dead_letter` (`destination_rejected`) |

Retryable + attempts left → `retry_scheduled`. Retryable + no attempts left → `dead_letter`
(`max_attempts_exhausted`). Classification lives in `app/worker/retry.py` as pure functions.

## Backoff

```
delay(n) = min(MAX_DELAY, BASE_DELAY * 2^(n-1))
delay   += random.uniform(0, 0.2 * delay)        # jitter
next_attempt_at = now + max(delay, retry_after)   # retry_after capped at MAX_DELAY
```

`n` = number of the attempt that just failed. Defaults: `BASE_DELAY=5s`, `MAX_DELAY=15min`,
`max_attempts=5`, `timeout=10s`. With 5 attempts: ~5 s, ~10 s, ~20 s, ~40 s between tries.
Jitter prevents many failed deliveries from retrying at exactly the same moment.

## Ingest idempotency (deduplication)

- Optional per endpoint: `event_id_header` (e.g. `X-Event-Id`, `Webhook-Id`).
- If set and present, the value is stored as `external_event_id`; the partial unique index
  `(endpoint_id, external_event_id)` rejects duplicates.
- Implementation: `INSERT … ON CONFLICT DO NOTHING RETURNING id`; on conflict, fetch the existing
  event and answer `200 {"status": "duplicate", "event_id": <existing>}`. No new deliveries.
- No body-similarity dedup. Not every provider sends a unique id.

## Replay

`POST /api/v1/events/{event_id}/replay` with a `destination_id` from the same project:

- creates a delivery with `is_replay = true`, `status = pending`, `next_attempt_at = now()`;
- uses the original stored body and content type (edited payloads are a possible future change);
- works for any destination of the project, linked or not, as long as it is `active`;
- does not modify the event or earlier deliveries.

## Cancel

Only `pending` or `retry_scheduled` deliveries can be cancelled (`409` otherwise). A `processing`
delivery can't be cancelled mid-flight; cancel it after it returns to `retry_scheduled`.

## Failure scenarios to test

| Scenario | Expected |
|---|---|
| Worker killed during HTTP call | lease expires, attempt marked `abandoned`, delivery reclaimed |
| Two workers poll at once | each delivery claimed by exactly one |
| DB down during ingest | `5xx`, nothing accepted |
| DB down in worker | worker logs, backs off, resumes; no lost deliveries |
| Destination timeout | `retryable_error`, `error_code=timeout` |
| Destination 429 with `Retry-After: 120` | next attempt ≥ 120 s later |
| Destination accepts but closes connection | retried (duplicate possible — at-least-once) |
| Stale worker finishes after reclaim | its TX2 updates 0 rows |
