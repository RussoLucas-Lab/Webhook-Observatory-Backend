## Why

`deliver-events` sends each delivery exactly once: a single `503`, a timeout or a worker crash ends
it (`dead_letter` with the placeholder reason `retries_not_enabled`, or a `processing` row stuck
forever). That is not the at-least-once guarantee of ADR-0002. This change makes the worker
reliable: transient failures are retried with exponential backoff, exhausted deliveries are parked
in `dead_letter` with a truthful reason, a crashed worker's delivery is recovered when its lease
expires, and an operator can cancel a delivery that is waiting. It is the "fail → retries → dead
letter" half of the V1 demo in `docs/product.md`.

Name and scope are taken as-is from `docs/roadmap.md`; the acceptance criteria are the failure
table in `docs/reliability.md`.

## What Changes

- **Retries.** A `retryable_error` attempt (408, 425, 429, 5xx, timeout, connection or transport
  error) with attempts left moves the delivery to `retry_scheduled` with a future `next_attempt_at`
  instead of `dead_letter`. The worker claims `retry_scheduled` deliveries when they are due, with
  the same exclusive claim, lease and fencing as `pending` ones. Every retry re-validates the
  destination URL and uses the same `Idempotency-Key`.
- **Exponential backoff + jitter.** `min(RETRY_MAX_DELAY_SECONDS, RETRY_BASE_DELAY_SECONDS × 2^(n−1))`
  plus up to 20 % random jitter, computed on the database clock.
- **`Retry-After`.** A valid `Retry-After` (seconds or HTTP-date) on a retryable response postpones
  the next attempt at least that long, capped at `RETRY_MAX_DELAY_SECONDS`.
- **Dead letter with real reasons.** A retryable failure on the last allowed attempt
  (`attempt_count == max_attempts`, the per-delivery snapshot) → `dead_letter` /
  `max_attempts_exhausted`. `non_retryable_response` and `destination_rejected` are unchanged.
  `retries_not_enabled` is no longer produced (existing rows keep it).
- **Lease expiry → `abandoned` + recovery.** A `processing` delivery whose lease has expired (worker
  killed, or its result could not be written) gets its open attempt marked `abandoned` and is
  attempted again; if that was its last allowed attempt it is dead-lettered
  (`max_attempts_exhausted`) instead. The crashed attempt counts towards `max_attempts` (ADR-0002).
- **Result classification.** A destination host that cannot be resolved at send time becomes a
  retryable failure (`dns_error`) instead of a permanent one, as `docs/reliability.md` lists it. An
  address that resolves to a non-public IP stays permanent (`destination_rejected`).
- **Cancel endpoint.** `POST /api/v1/deliveries/{delivery_id}/cancel` → `200` with the delivery now
  `cancelled`; only `pending` / `retry_scheduled` deliveries can be cancelled, otherwise `409`
  problem+json.
- **New settings:** `RETRY_BASE_DELAY_SECONDS` (default 5) and `RETRY_MAX_DELAY_SECONDS`
  (default 900), validated in `app/config.py`. Both are already listed in `.env.example`.
- **Migration `0007`:** one partial index, `deliveries(lease_expires_at) WHERE status =
  'processing'`, for the expired-lease query. No table, column or enum changes: `deliver-events`
  created the full state and outcome sets.
- **New ADR-0009** (retry scheduling and expired-lease recovery). It amends one consequence line of
  ADR-0008 (how expired leases are picked up); the claim/lease/fencing protocol itself is unchanged.

Seven decisions with real trade-offs are listed as Open Questions in `design.md`, each with options
and a recommendation. Specs and tasks assume the recommended options; nothing is implemented until
the developer confirms them.

Non-goals (explicitly out of scope):

- Replay (`POST /events/{id}/replay`, `is_replay` deliveries) → `add-replay`. A dead-lettered
  delivery stays dead-lettered; there is no "retry now" endpoint (`docs/README.md`: replay only).
- HMAC verification of inbound webhooks → `verify-signatures`.
- Event deduplication → `deduplicate-events`.
- Structured JSON logs, metrics (`webhook_deliveries_dead_letter` etc.) → `add-structured-logging`,
  `add-metrics`. `LISTEN/NOTIFY` wake-up → `listen-notify-wakeup`.
- Possible future changes noted, not done here: per-destination backoff settings; storing the
  received `Retry-After` on the attempt; a circuit breaker that pauses a destination after repeated
  failures; cancelling a delivery while it is in flight; retrying the finish transaction in-process
  before giving up; bulk cancel.

## Capabilities

### New Capabilities

None. Retry behaviour belongs to the existing `delivery-dispatch` capability and cancel to
`deliveries`.

### Modified Capabilities
- `delivery-dispatch`: the claim also takes due `retry_scheduled` deliveries; a finished attempt now
  leads to `succeeded`, `retry_scheduled` or `dead_letter`; new requirements for backoff + jitter,
  `Retry-After`, exhausted attempts and expired-lease recovery (`abandoned`); unresolvable host
  reclassified as retryable; a late result after recovery still cannot overwrite the delivery.
- `deliveries`: new cancel operation (`POST /deliveries/{delivery_id}/cancel`).
- `worker-process`: a failure to record a result (database down) no longer strands the delivery; it
  is recovered when its lease expires.
- `app-configuration`: new validated settings `RETRY_BASE_DELAY_SECONDS` and
  `RETRY_MAX_DELAY_SECONDS`.

## Impact

- Code: new `app/worker/retry.py` (pure: backoff, `Retry-After` parsing, retry decision);
  `app/worker/results.py` (drop `retries_not_enabled` mapping, `dns_error`, `lease_expired`);
  `app/worker/sender.py` (read `Retry-After`); `app/worker/claim.py` (claim condition, expired-lease
  recovery, finish with `retry_scheduled`, lock order); `app/worker/__main__.py` (wiring, log lines);
  `app/deliveries/{service,router}.py` (cancel); `app/deliveries/models.py` (index);
  `app/config.py` (two settings); new migration `migrations/versions/2026_12_xx_0007_*.py`.
- API: one new admin route. No change to existing representations (`retry_scheduled`, `cancelled`
  and `abandoned` are already in the published enums).
- Infra: none. No new dependency, no new service.
- Tests: unit tests for backoff (injected random source), `Retry-After` parsing, the retry decision
  and settings; integration tests for retry scheduling, exhaustion, lease recovery (two workers),
  the cancel endpoint and its race with a claim, and each row of the failure table.
- Docs: `docs/roadmap.md` (🟨 now, ✅ on archive); `docs/reliability.md` (claim/recovery SQL as
  implemented, backoff formula with jitter on top of `Retry-After`, classification table,
  `retry.py` vs `results.py`); `docs/domain.md` (state machine: recovery path, reasons);
  `docs/data-model.md` (lease index created, `lease_expired` / `dns_error` codes); `docs/api.md`
  (cancel no longer "arrives with"); `docs/security.md` (unresolvable host: no request sent, but
  retried); `docs/architecture.md`; new `docs/decisions/0009-retry-scheduling-and-lease-recovery.md`
  and a pointer to it from ADR-0008.
