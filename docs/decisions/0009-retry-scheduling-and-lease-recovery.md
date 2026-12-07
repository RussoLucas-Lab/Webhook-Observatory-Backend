# ADR-0009: Retry scheduling and expired-lease recovery

- **Status:** accepted
- **Date:** 2026-12-07
- **Related change:** `add-retries-and-dead-letter`

## Context

ADR-0008 left two things open: what happens after a retryable failure, and who picks up a delivery
whose worker never reported back. Both must keep the at-least-once guarantee (ADR-0002) without
letting a stale worker overwrite newer state.

## Options considered

Recovery of expired leases:

1. **An extra `OR` branch in the claim** (`status = 'processing' AND lease_expires_at < now()`).
   One query, but the claim only joins active destinations, so an expired lease on a disabled
   destination stays `processing` forever and cannot be cancelled. It also needs a second statement
   for the last-attempt case.
2. **A recovery statement before the claim**, moving expired deliveries to `retry_scheduled` or
   `dead_letter`. The claim stays simple and each statement matches one partial index.

A late result for an attempt already marked `abandoned`: keep the mark (hides that the destination
answered), or let the real outcome replace it on the attempt only.

## Decision

- **Retry policy is a pure function** (`app/worker/retry.py`): outcome, attempt number and the
  delivery's `max_attempts` give the next state and delay. Jitter is injected, so tests are exact.
- **Delay:** `min(cap, base × 2^(n−1))`; raised to `Retry-After` (itself capped) when larger; then
  up to 20 % jitter **on top**, also on top of `Retry-After`, so rate-limited deliveries do not all
  come back at the same instant.
- **Database clock:** `next_attempt_at` and leases are set and compared with PostgreSQL's `now()`,
  so a worker with a skewed clock changes nothing.
- **Recovery (option 2):** in TX1, before the claim, with `FOR UPDATE SKIP LOCKED`. The attempt
  becomes `abandoned` and counts towards `max_attempts`, so a delivery that kills the worker every
  time ends in `dead_letter` instead of looping.
- **Late results** replace `abandoned` on their own attempt; the delivery is never touched
  (the `attempt_count` fence).
- **One lock order:** delivery row, then attempt row, in claim, recovery and finish. Opposite orders
  could deadlock.
- **Cancel under a row lock:** `SELECT … FOR UPDATE`. Either the claim wins (cancel answers `409`)
  or the cancel wins (the claim skips the locked row, and then never matches it).

## Consequences

- Amends ADR-0008: there is no `OR` branch in the claim, and TX2 now updates the delivery before the
  attempt.
- A recovered delivery is briefly `retry_scheduled`, and stays so while its destination is disabled.
- The worker runs one extra statement per poll, cheap thanks to the partial index on
  `lease_expires_at`.
- Duplicates remain possible (crash after send); destinations deduplicate with `Idempotency-Key`.
