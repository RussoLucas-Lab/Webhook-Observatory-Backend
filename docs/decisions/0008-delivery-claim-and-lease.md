# ADR-0008: Delivery claim, lease and fencing

- **Status:** accepted
- **Date:** 2026-12-04
- **Related change:** `deliver-events`

## Context

ADR-0001 chose PostgreSQL as the job queue. It does not say *how* a worker takes a delivery safely
while other workers do the same, nor what happens around the slow, unreliable network call.

## Options considered

1. **One long transaction** — claim, send, update, commit. Simple, but it holds a pooled connection
   and row locks for up to 30+ seconds per destination, and a crash mid-call rolls back the record
   that we tried while the destination may already have processed the request.
2. **Advisory locks** — no row state needed, but they are not durable across crashes and invisible
   in the data (nothing to show in the API).
3. **A `claimed_by` worker id without a lease** — visible, but a dead worker's rows are stuck
   forever: nothing says when a claim may be taken over.
4. **Two short transactions with a lease** — claim durably, send with no transaction open, finish.

## Decision

Option 4.

- **TX1 (claim):** `SELECT … FOR UPDATE OF d SKIP LOCKED` in a CTE, then `UPDATE … SET status =
  'processing', attempt_count = attempt_count + 1, lease_expires_at = now() + LEASE_SECONDS`, and
  insert an `in_progress` attempt row. Commit. `SKIP LOCKED` gives concurrent claimers disjoint
  batches without waiting for each other.
- **Network:** URL validation (DNS), auth decryption and the HTTP call run with no transaction and no
  pooled connection held.
- **TX2 (finish):** finish the attempt row, then update the delivery guarded by
  `WHERE status = 'processing' AND attempt_count = :n`.
- **Attempt row at claim time:** the claim is visible in history even if the worker dies mid-call.
- **Lease length rule:** `LEASE_SECONDS` must exceed the longest attempt (3 s DNS + 30 s maximum
  `timeout_ms` + margin), so it is validated `>= 45` (default 60). Otherwise a healthy slow attempt
  could be reclaimed while still running and sent twice.
- **`attempt_count` as fencing token:** a worker that stalled past its lease and is superseded by a
  newer claim finds `attempt_count` changed; its late result updates nothing at delivery level (its
  own attempt row is still finished, for history).

## Consequences

- Reclaiming expired leases is not implemented in `deliver-events`: a crash leaves a visible
  `processing` delivery until `add-retries-and-dead-letter` adds the extra `OR` branch to the claim.
  The lease and the fence are already in place, so that change needs no schema change.
- At-least-once (ADR-0002): a crash between sending and TX2 may cause a repeat send after reclaim;
  destinations deduplicate with the `Idempotency-Key` header.
- Two extra short transactions per attempt; negligible next to the HTTP call.
- Amended by [ADR-0009](0009-retry-scheduling-and-lease-recovery.md): recovery is a separate
  statement rather than an `OR` branch, and TX2 locks the delivery before the attempt.
