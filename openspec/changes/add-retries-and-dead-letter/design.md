## Context

`deliver-events` shipped the worker (migration `0006`, ADR-0008): TX1 claims `pending` deliveries
with `FOR UPDATE OF d SKIP LOCKED`, sets `processing` + a lease, increments `attempt_count` and
inserts an `in_progress` attempt; the HTTP call runs with no transaction open; TX2 finishes the
attempt and updates the delivery guarded by `status = 'processing' AND attempt_count = :n`.

What exists today, checked against the code:

- `app/worker/claim.py` — `_CLAIM` (only `d.status = 'pending'`), `claim_batch`, `finish`. `finish`
  always sets `completed_at` and a terminal status, and updates the attempt row **before** the
  delivery row.
- `app/worker/results.py` — pure classification. `delivery_outcome` maps `retryable_error` to
  `dead_letter` / `retries_not_enabled` (the placeholder this change removes).
- `app/worker/sender.py` — validates the URL, decrypts the auth header, POSTs; reads only the
  status and the first 2 KB of the body. Response headers are not looked at.
- `app/worker/__main__.py` — one claim, `asyncio.gather` over the batch, wait if the batch was not
  full. A finish that fails (database down) or a bug in `send` leaves the delivery `processing`
  forever: nothing looks at `lease_expires_at` yet.
- Schema: all six delivery statuses and five attempt outcomes already exist, plus the CHECKs
  (`lease_iff_processing`, `completed_iff_terminal`, `reason_iff_dead_letter`) and the partial index
  `ix_deliveries_due` over `status IN ('pending', 'retry_scheduled')`. `dead_letter_reason` and
  `last_error_code` are `varchar`, so new values need no DDL.
- `app/config.py` has no retry settings; `.env.example` already lists `RETRY_BASE_DELAY_SECONDS=5`
  and `RETRY_MAX_DELAY_SECONDS=900` (ignored until now).
- `app/url_safety.py` raises `UrlRejected("host_not_resolvable")` for a DNS failure or timeout, a
  reason distinguishable from `non_public_address`.

Constraints: PostgreSQL is the only stateful dependency and the queue (ADR-0001); at-least-once
with a stable `Idempotency-Key`, and a crashed attempt counts towards `max_attempts` (ADR-0002);
URL re-validated before every attempt, no redirects (ADR-0006); two short transactions around the
network call, lease, `attempt_count` fencing (ADR-0008); never a transaction open during HTTP.

## Goals / Non-Goals

**Goals:**
- A transient failure is retried with growing, jittered delays; a destination's `Retry-After` is
  respected within a cap.
- A delivery always ends in a state that tells the truth: `succeeded`, `dead_letter` with a reason,
  or `cancelled`. Nothing stays `processing` after its lease.
- A crashed or stalled worker cannot lose a delivery, and cannot overwrite what a newer attempt did.
- Cancel is safe against a concurrent claim.
- Every row of the failure table in `docs/reliability.md` is a test.
- No new infrastructure, no new table or column; the retry decision is a pure, unit-testable function.

**Non-Goals:**
- Replay → `add-replay`. Signature verification → `verify-signatures`. Deduplication →
  `deduplicate-events`. JSON logs / metrics → later changes.
- Per-destination backoff settings, circuit breaking, cancelling in flight, storing `Retry-After`
  on the attempt, a "retry now" endpoint: possible future changes.

## Decisions

### D1. The retry decision is a pure function (`app/worker/retry.py`)

`results.py` keeps answering "what happened in this attempt" (outcome + `error_code`). The new
`retry.py` answers "what happens to the delivery next". Splitting them keeps both free of I/O, so
the whole policy is covered by fast unit tests with no database and no clock.

```python
@dataclass(frozen=True)
class Decision:
    status: DeliveryStatus            # succeeded | retry_scheduled | dead_letter
    dead_letter_reason: str | None
    delay_seconds: float | None       # only for retry_scheduled

def decide(result: AttemptResult, attempt_number: int, max_attempts: int, *,
           base: float, cap: float, jitter: Jitter = random.uniform) -> Decision: ...
```

| Attempt outcome | Condition | Delivery | `dead_letter_reason` |
|---|---|---|---|
| `success` | — | `succeeded` | — |
| `retryable_error` | `attempt_number < max_attempts` | `retry_scheduled` | — |
| `retryable_error` | `attempt_number >= max_attempts` | `dead_letter` | `max_attempts_exhausted` |
| `permanent_error` with `url_rejected` / `auth_header_unreadable` | — | `dead_letter` | `destination_rejected` |
| `permanent_error` otherwise | — | `dead_letter` | `non_retryable_response` |

- `delivery_outcome` and `REASON_RETRIES_NOT_ENABLED` are deleted from `results.py`. Old rows keep
  the value (`docs/domain.md` already says so); no data migration.
- `max_attempts` is the **delivery's snapshot** (domain rule 5, existing `deliveries` spec), read in
  the claim and carried on `Job`. This was settled by `add-destinations` / `deliver-events` and is
  not reopened: the limit is per destination, copied to the delivery at creation. Backoff timing
  (`RETRY_*`) is global configuration; per-destination timing is a possible future change.
- `jitter` is injected (default `random.uniform`), so tests pass a fixed function instead of
  seeding a global generator.

### D2. Backoff, jitter and `Retry-After`

```python
def backoff_seconds(attempt_number, *, base, cap, retry_after=None, jitter=random.uniform):
    floor = min(cap, base * 2 ** (attempt_number - 1))        # exponential, capped
    if retry_after is not None:
        floor = max(floor, min(retry_after, cap))             # never earlier than asked, capped
    return floor + jitter(0.0, 0.2 * floor)                   # +0..20 %
```

With the defaults (`base=5`, `cap=900`, `max_attempts=5`) the waits are about 5, 10, 20 and 40 s.

- **Why exponential.** A destination that is down is not helped by being hit every second; each
  failure is evidence it needs more time. Doubling gives fast recovery from a blip and backs off
  quickly from an outage. The cap keeps the worst case bounded and visible.
- **Why jitter.** When a destination goes down, every delivery to it fails at about the same time.
  Without jitter they would all retry at exactly +5 s, then +10 s: synchronized waves that hit a
  recovering service all at once (the "thundering herd"). A random extra spreads each wave out.
- **Why jitter is added *on top* (Open Question 3).** The delay never goes below the exponential
  value, so delays still grow and the demo stays readable ("about 5, 10, 20, 40 s").
- **Why jitter also goes on top of `Retry-After`.** `docs/reliability.md` has
  `max(delay_with_jitter, retry_after)`, which makes every rate-limited delivery retry at *exactly*
  the requested instant: a synchronized wave aimed at the one destination that just said it is
  overloaded. Adding the jitter after the `max` still satisfies "next attempt ≥ `Retry-After`" and
  spreads them. This is a deliberate deviation from the doc formula; the doc is updated (task 10.2).
- **Why `Retry-After` is capped (Open Question 4).** It is a value chosen by a third party. Without
  a cap a destination could park a delivery for a year; it would sit in `retry_scheduled` looking
  healthy. With the cap, the worst case per delivery is `max_attempts × 1.2 × cap`.
- **Parsing** (`parse_retry_after(value, now) -> float | None`, pure): digits only → seconds;
  otherwise `email.utils.parsedate_to_datetime` → seconds until that date. Anything else (negative,
  decimal, garbage, a date in the past, several values) → `None`, i.e. plain backoff.
- **Where it is read.** `sender.send` reads the `Retry-After` response header only when the status
  is classified `retryable_error` and puts the parsed seconds on `AttemptResult.retry_after`. It is
  not stored: the effect is visible in `next_attempt_at`.
- **Which clock.** The delay is computed in Python but applied in SQL:
  `next_attempt_at = now() + make_interval(secs => :delay)`. The claim compares
  `next_attempt_at <= now()` on the database clock too, so worker containers with a skewed clock
  cannot make a delivery due early or late. (`now()` is the transaction start time; TX2 is a few
  milliseconds long, so that is also the attempt's `finished_at`.)

### D3. Claim: one more status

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
    lease_expires_at = now() + make_interval(secs => CAST(:lease_seconds AS double precision)),
    updated_at = now()
FROM due
WHERE d.id = due.id
RETURNING d.id, d.attempt_count, d.max_attempts;
```

- The only changes are `IN ('pending', 'retry_scheduled')` and `max_attempts` in `RETURNING`. The
  predicate now matches the partial index `ix_deliveries_due` exactly, which was created with both
  statuses for this moment.
- `ORDER BY next_attempt_at` mixes first attempts and retries by due time: a backlog of retries
  cannot starve new deliveries, nor the other way round.
- The join on `dst.status = 'active'` already pauses `retry_scheduled` deliveries of a disabled
  destination (domain rule 6).
- Everything after the claim (URL validation, auth decryption, request) is the same code path for
  attempt 1 and attempt N, so ADR-0006's "validate before every attempt" holds for retries with no
  extra code. `X-Webhook-Observatory-Attempt` already comes from `attempt_count`.

### D4. Expired leases: a recovery statement before the claim (Open Question 1)

A lease is a promise with a deadline: "worker X owns this delivery until T". If T passes and the
delivery is still `processing`, the owner is dead, stalled, or could not write its result. Nobody
can tell which, and the destination may or may not have received the request, so the only safe move
is to try again (at-least-once, ADR-0002) and to record what we know about the old attempt: it was
`abandoned`.

At the start of TX1, before the claim, in the same transaction:

```sql
WITH expired AS (
    SELECT d.id, d.attempt_count, (d.attempt_count >= d.max_attempts) AS exhausted
    FROM deliveries d
    WHERE d.status = 'processing' AND d.lease_expires_at < now()
    FOR UPDATE SKIP LOCKED
),
abandoned AS (
    UPDATE delivery_attempts a
    SET outcome = 'abandoned',
        finished_at = now(),
        error_code = 'lease_expired',
        error_message = 'The worker did not report a result before its lease expired.'
    FROM expired e
    WHERE a.delivery_id = e.id
      AND a.attempt_number = e.attempt_count
      AND a.outcome = 'in_progress'
)
UPDATE deliveries d
SET status = (CASE WHEN e.exhausted THEN 'dead_letter' ELSE 'retry_scheduled' END)::delivery_status,
    dead_letter_reason = CASE WHEN e.exhausted THEN 'max_attempts_exhausted' END,
    completed_at = CASE WHEN e.exhausted THEN now() END,
    next_attempt_at = CASE WHEN e.exhausted THEN d.next_attempt_at ELSE now() END,
    lease_expires_at = NULL,
    last_error_code = 'lease_expired',
    updated_at = now()
FROM expired e
WHERE d.id = e.id
RETURNING d.id, d.attempt_count, d.status;
```

- **One statement, both cases.** `docs/reliability.md` already needs "a small `UPDATE` run before
  each claim" for the last-attempt edge case. This is that statement, extended to also hand
  deliveries with attempts left back to the queue as `retry_scheduled`, due now. The claim that
  follows in the same transaction sees its own writes and picks them up (subject to batch size and
  destination status), so normally nobody observes the intermediate state.
- **Why not the `OR (status = 'processing' AND lease_expires_at < now())` branch from the doc.**
  (a) The claim joins `destinations … status = 'active'`, so an expired lease on a *disabled*
  destination would stay `processing` forever: looks stuck, and cannot be cancelled because cancel
  only accepts `pending` / `retry_scheduled`. As `retry_scheduled` it pauses like any other
  delivery and can be cancelled. (b) An `OR` across two partial indexes with `ORDER BY … LIMIT` is
  harder for the planner than two statements that each match one index. (c) The claim stays a
  one-line diff, and "mark the old attempt `abandoned`" is not spread over two statements.
  Cost: the state diagram gains `processing → retry_scheduled` on lease expiry instead of
  `processing → processing`, and ADR-0008's consequence line ("adds the extra `OR` branch to the
  claim") is amended by ADR-0009.
- **Data-modifying CTE.** `abandoned` is not referenced by the main query; PostgreSQL still runs
  data-modifying CTEs to completion. All three parts see the same snapshot and touch different
  rows/tables, so there is no ordering problem inside the statement.
- **`FOR UPDATE SKIP LOCKED`, no `LIMIT`.** Two workers polling at the same instant must not both
  recover the same row, and must not queue behind each other: the second skips rows the first has
  locked, and after the first commits they no longer match `status = 'processing'`. No `LIMIT`
  because the set is bounded by what workers had in flight (`workers × WORKER_BATCH_SIZE`).
- **Retried immediately, without backoff.** At least `LEASE_SECONDS` (≥ 45 s) have already passed
  since the attempt started; that is the delay.
- **The abandoned attempt counts.** `attempt_count` is not decremented (ADR-0002). A delivery that
  crashes the worker every time ("poison pill") therefore ends in `dead_letter` /
  `max_attempts_exhausted` after `max_attempts` leases instead of looping forever.
- **Clock.** The lease is set and compared with the database's `now()`, never the worker's clock.
- **Index.** `ix_deliveries_lease_expires_at ON deliveries (lease_expires_at) WHERE status =
  'processing'` (migration `0007`) keeps this statement an index probe on a tiny index on every
  poll, including the idle ones.
- `claim_in_transaction` returns the claimed jobs and the recovered rows; the loop logs one
  `delivery.lease_expired` line per recovered row.

### D5. Finish (TX2): three destinations, and a lock order

```sql
-- 1. the delivery, fenced
UPDATE deliveries
SET status = :status,                       -- succeeded | retry_scheduled | dead_letter
    lease_expires_at = NULL,
    last_error_code = :error_code,          -- NULL on success
    dead_letter_reason = :reason,           -- only for dead_letter
    completed_at = CASE WHEN :terminal THEN now() END,
    next_attempt_at = CASE WHEN :delay IS NULL THEN next_attempt_at
                           ELSE now() + make_interval(secs => CAST(:delay AS double precision)) END,
    updated_at = now()
WHERE id = :id AND status = 'processing' AND attempt_count = :n;

-- 2. the attempt, always
UPDATE delivery_attempts
SET outcome = :outcome, http_status = :http_status, error_code = :error_code,
    error_message = :error_message, response_excerpt = :excerpt,
    finished_at = now(), duration_ms = :duration_ms
WHERE delivery_id = :id AND attempt_number = :n AND outcome IN ('in_progress', 'abandoned');
COMMIT;
```

- **Fencing is unchanged and now load-bearing.** After recovery the delivery is `retry_scheduled`
  (or already `processing` again with `attempt_count = n + 1`), so a stalled worker's late
  `UPDATE … WHERE status = 'processing' AND attempt_count = :n` matches 0 rows. Its result cannot
  reschedule, dead-letter or "succeed" a delivery that someone else now owns. It logs
  `delivery.lease_lost`.
- **The late result is still written on the attempt (Open Question 2).** The existing spec says a
  worker that lost its claim records "only its own attempt's result". With recovery, that attempt
  has been marked `abandoned`; accepting `outcome IN ('in_progress', 'abandoned')` lets the real
  outcome replace the mark. History then reads "attempt 1: `success` 200, attempt 2: `success`
  200", which is exactly the explanation an operator needs for a duplicate at the destination.
  `abandoned` remains only on attempts that truly never reported.
- **Lock order: delivery first, then attempt.** Today `finish` updates the attempt first. Recovery
  (D4) locks the delivery first, then updates the attempt. Two transactions taking the same two
  locks in opposite orders can deadlock (each holds one and waits for the other; PostgreSQL aborts
  one after `deadlock_timeout`). Making every writer go delivery → attempt (claim already does)
  removes the possibility. A non-matching `UPDATE` in step 1 may briefly wait for the row lock but
  does not keep it.
- `finish(session, job, result, decision)` takes the `Decision` computed by `retry.decide` just
  before TX2 opens. Nothing about TX1/TX2 placement changes: no transaction is open during DNS or
  HTTP.

### D6. Failure behaviour, case by case

| Failure | What happens |
|---|---|
| Worker killed between TX1 and TX2 | Delivery stays `processing` until the lease expires; D4 marks the attempt `abandoned` and re-queues or dead-letters it. |
| Database down in TX1 | `worker.claim_failed`, wait the poll interval, try again. Nothing was claimed, nothing is lost. |
| Database down in TX2 | `worker.finish_failed`; the result is lost, the delivery is recovered by D4 after the lease → the destination may get a duplicate with the same `Idempotency-Key`. |
| Bug in `send` (unexpected exception) | Logged with the exception type only; recovered by D4; bounded by `max_attempts`. |
| Worker stalls past its lease, then finishes | Delivery already recovered; TX2 matches 0 delivery rows; its attempt gets its real outcome. |
| Destination answers but the connection drops first | `request_error` / `timeout` → `retry_scheduled`; duplicate possible (at-least-once). |
| Destination disabled while a retry is scheduled | Not claimed; stays `retry_scheduled`; resumes when re-enabled, or can be cancelled. |
| Destination URL fixed between attempts | The next attempt uses the current URL (read in TX1), and is validated again. |

### D7. Classification change: unresolvable host is retryable (Open Question 7)

`results.classify_exception` maps `UrlRejected` with reason `host_not_resolvable` to
`retryable_error` / `dns_error` (fixed message "The destination host could not be resolved.").
Every other `UrlRejected` reason stays `permanent_error` / `url_rejected` → `destination_rejected`.

Why: a DNS failure is the textbook transient error, and `docs/reliability.md` lists it as
retryable, while the current spec dead-letters it on the first attempt. That was harmless when
nothing was retried; with retries it would be the one transient failure that is not. Security is
unchanged: the check still fails closed, **no request is sent** for that attempt, and the next
attempt resolves and validates again. What stays permanent is a host that *does* resolve, to a
non-public address: that is a configuration (or attack) signal, not a blip.

### D8. Cancel (`POST /api/v1/deliveries/{delivery_id}/cancel`)

```sql
BEGIN;
SELECT * FROM deliveries WHERE id = :id FOR UPDATE;          -- session.get(..., with_for_update=True)
-- no row                               → 404
-- status = 'cancelled'                 → 200, nothing written        (Open Question 6)
-- status IN ('pending','retry_scheduled'):
UPDATE deliveries SET status = 'cancelled', completed_at = now(), updated_at = now() WHERE id = :id;
--                                      → 200 with the delivery
-- status IN ('processing','succeeded','dead_letter') → 409 "Delivery is <status> and cannot be cancelled."
COMMIT;
```

- **The race with a claim, and why a row lock settles it.** Cancel and claim both want to change
  the same row from `pending`. Whoever locks it first wins:
  - *Claim first:* cancel's plain `FOR UPDATE` **waits** (milliseconds: TX1 does no I/O besides
    SQL), then reads the committed row, sees `processing`, answers `409`. Waiting is right here: the
    API must give a definite answer about this one row.
  - *Cancel first:* the worker's `FOR UPDATE … SKIP LOCKED` **skips** the locked row and takes
    others; after cancel commits the row is `cancelled` and never matches the claim again.
  Without the lock (read status, then update) a claim could slip in between and a "cancelled"
  delivery would be sent. The same statement choice (`with_for_update`) is already used by the
  destination `PATCH`.
- **`processing` is `409` (Open Question 5).** The request may already be on the wire; pretending it
  was cancelled would be a lie. The operator can cancel once it is back in `retry_scheduled`.
- Cancel keeps `attempt_count`, `last_error_code`, `next_attempt_at` and all attempts.
  `lease_expires_at` is already `NULL` in both cancellable states, `dead_letter_reason` stays
  `NULL`; the three CHECK constraints hold.
- Layout: `service.cancel(session, delivery_id) -> DeliveryRead | None` raising a small
  `NotCancellable(status)` error that the router turns into `HTTPException(409, …)`; thin router,
  response model `DeliveryRead`. The route is under `api_router`, so the admin dependency applies.
- The `409` detail contains only the status. No delivery response has ever carried the destination
  URL or auth header; that stays true.

### D9. Settings (`app/config.py`)

| Setting | Type / default | Validation |
|---|---|---|
| `RETRY_BASE_DELAY_SECONDS` | `float = 5.0` | `> 0` |
| `RETRY_MAX_DELAY_SECONDS` | `float = 900.0` | `>= RETRY_BASE_DELAY_SECONDS`, `<= 86400` |

Floats, like `WORKER_POLL_INTERVAL_SECONDS`, so integration tests can use delays of milliseconds.
The cross-field rule is a `field_validator` on the max reading `info.data` (the pattern already
used for `ALLOW_PRIVATE_DESTINATIONS`), so the error names `RETRY_MAX_DELAY_SECONDS`.
`LEASE_SECONDS` is unchanged: retries do not make an attempt longer.

### D10. Migration `0007`

```sql
-- upgrade
CREATE INDEX ix_deliveries_lease_expires_at ON deliveries (lease_expires_at)
    WHERE status = 'processing';
-- downgrade
DROP INDEX ix_deliveries_lease_expires_at;
```

Declared on the model (`Index(..., postgresql_where=text("status = 'processing'"))`), revision
`0007`, `down_revision = "0006"`. No table, column, enum or data change. Rows already
`dead_letter` / `retries_not_enabled` are left as they are (truthful history; they can be replayed
after `add-replay`). Rows stuck in `processing` from before this change are recovered by the first
worker iteration after deploy.

### D11. Logging

Ids and codes only, as today: `delivery.succeeded`, `delivery.retry_scheduled delivery_id=…
attempt=… error_code=… delay_seconds=…`, `delivery.dead_lettered delivery_id=… attempt=… reason=…
error_code=…`, `delivery.lease_expired delivery_id=… attempt=… status=…`, `delivery.lease_lost`,
`worker.claim_failed`, `worker.finish_failed`. Never the URL, a header (including `Retry-After`'s
raw value), the body, the excerpt or an HTTPX exception text.

### D12. ADR-0009: retry scheduling and expired-lease recovery

Records the durable decisions of this change: retry policy as a pure function; exponential backoff
with additive jitter and a capped `Retry-After`, applied on the database clock; expired leases
recovered by a separate statement into `retry_scheduled` (amending the "extra `OR` branch"
consequence of ADR-0008, which gets a pointer); a late result updates its attempt but never the
delivery; single lock order delivery → attempt; cancel under a row lock. ADR-0001, 0002 and 0006
are respected unchanged.

## Risks / Trade-offs

- [Recovery cannot tell a dead worker from a slow one] → `LEASE_SECONDS ≥ 45` exceeds the longest
  possible attempt (3 s DNS + 30 s timeout + margin), so a healthy attempt is never recovered; a
  truly stalled worker is fenced by `attempt_count` (D5).
- [Duplicates at the destination: crash after send, database down in TX2, dropped response] →
  inherent to at-least-once (ADR-0002); every attempt of a delivery carries the same
  `Idempotency-Key`.
- [A destination that is down for longer than the whole schedule (≈ 75 s with the defaults) ends in
  `dead_letter`] → intended; raise `max_attempts` (up to 10 → about 36 minutes of waiting, the last
  delay being the 15 min cap) or replay later (`add-replay`).
- [Recovered deliveries are briefly `retry_scheduled`, and stay so if their destination is disabled
  or the batch is full] → truthful ("waiting for another try") and cancellable; documented in
  `docs/domain.md`.
- [One recovery statement per poll, also when idle] → partial index over at most a handful of
  `processing` rows; negligible next to the claim itself.
- [`Retry-After` capped at `RETRY_MAX_DELAY_SECONDS` can retry earlier than a destination asked
  when it asks for more than 15 min] → accepted; the alternative is deliveries parked for hours.
- [Batch + `gather`: a slow destination delays the next claim, so a due retry can start up to one
  attempt-length late] → delays are minimums, not appointments; unchanged from `deliver-events`.
- [Timing-sensitive tests] → the policy is tested as a pure function with an injected jitter;
  integration tests assert `next_attempt_at` relative to the attempt's `finished_at` (both `now()`
  of TX2) and make deliveries due by updating `next_attempt_at` / `lease_expires_at` in SQL instead
  of sleeping.
- [Unresolvable host retried up to `max_attempts` times] → bounded, and no request is ever sent
  without a passing check.

## Migration Plan

1. `docker compose run --rm api alembic upgrade head` → `0007` creates the index (instant at this
   size; no lock concerns).
2. `docker compose up -d --build` restarts `api` (cancel route) and `worker` (retries, recovery).
   The first worker iteration recovers any delivery left `processing` by the previous version.
3. Rollback: revert the code, `alembic downgrade -1` (drops the index). Deliveries then in
   `retry_scheduled` would be ignored by the old worker (it only claims `pending`); before rolling
   back, cancel them or let them finish.

## Open Questions

Each has a recommendation; specs and tasks assume the recommended option. Task 1.1 confirms them
with the developer before any code is written.

**Resolved 2026-12-07:** the developer approved the recommended option for all seven questions
(1 B, 2 B, 3 A, 4 A, 5 A, 6 A, 7 B). No spec, design or task changes were needed.

1. **How is a delivery with an expired lease picked up again?**
   - A. As in `docs/reliability.md`: an extra `OR (status = 'processing' AND lease_expires_at <
     now())` branch in the claim, which marks the previous attempt `abandoned` in the same
     transaction, plus a separate small `UPDATE` for the "last attempt" case. State machine stays
     `processing → processing`. But an expired lease on a disabled destination stays `processing`
     forever (the claim joins active destinations only) and cannot be cancelled; the claim query
     gets an `OR` over two partial indexes.
   - B. One recovery statement before the claim (D4): expired → attempt `abandoned`, delivery →
     `retry_scheduled` due now (or `dead_letter` / `max_attempts_exhausted` on the last attempt);
     the normal claim then takes it — **recommended**. Less SQL overall, each statement matches one
     index, disabled destinations pause properly and stay cancellable. Costs: deviates from the doc
     and from one consequence line of ADR-0008 (→ ADR-0009), and `retry_scheduled` can be observed
     between recovery and the next claim.
   - If A is chosen: spec scenario "Expired lease of a disabled destination" changes (stays
     `processing`), and the requirement text "become `retry_scheduled`, due immediately" becomes
     "is claimed again".
2. **A worker reports a result for an attempt that was already marked `abandoned`. What is kept?**
   - A. `abandoned` is final; the late result is only logged. Simplest (today's `WHERE outcome =
     'in_progress'` guard stays), but history hides that the destination did answer, and it
     contradicts the current spec ("recording only its own attempt's result").
   - B. The late result replaces `abandoned` on that attempt; the delivery is never touched —
     **recommended**. Matches the existing spec, explains duplicates in the attempt history, one
     changed `WHERE` clause.
   - C. As B, and additionally let a late *success* complete the delivery if it has not been
     claimed again. Fewer duplicates, but weakens the fence into "sometimes"; possible future
     change.
3. **Jitter strategy.**
   - A. Additive: `delay + uniform(0, 0.2 × delay)` after the cap (as `docs/reliability.md`) —
     **recommended**. Delays never shrink below the exponential value, the demo stays predictable
     (~5, 10, 20, 40 s), and 20 % is plenty of spread at this scale. Note the cap is on the base:
     the real maximum is `1.2 × RETRY_MAX_DELAY_SECONDS`, so capped deliveries still spread out.
   - B. Full jitter: `uniform(0, delay)` (AWS's recommendation for large fleets). Best at breaking
     up herds, but a retry can come almost immediately and the sequence is hard to read in a demo
     or assert in a test.
   - C. Equal jitter: `delay / 2 + uniform(0, delay / 2)`. A middle ground; average delay is 25 %
     shorter than nominal.
4. **`Retry-After`: which responses, and what upper limit?**
   - A. Honour it on any response classified retryable (408, 425, 429 **and 5xx**, since `503` is
     the status the HTTP spec defines it for), capped at `RETRY_MAX_DELAY_SECONDS`, with the usual
     jitter on top — **recommended**. One knob, bounded worst case.
     (`docs/reliability.md` mentions it only on the 408/425/429 row; honouring it on `503` too is a
     small widening.)
   - B. A separate, larger cap (e.g. `RETRY_AFTER_MAX_SECONDS=3600`). More faithful to the
     destination, one more setting, deliveries can sit for an hour per attempt.
   - C. No cap, or dead-letter at once (`retry_after_too_long`) when the value exceeds the cap.
     Honest, but a new reason value and a destination-controlled way to kill deliveries.
5. **Cancelling a delivery that is `processing`.**
   - A. `409`; the operator cancels again once it is back in `retry_scheduled` (as
     `docs/reliability.md`) — **recommended**. States never lie: `cancelled` means "we stopped
     before sending again".
   - B. Mark it `cancelled` immediately; the in-flight worker's TX2 is fenced out (status is no
     longer `processing`) and only records its attempt. No schema change, but a `cancelled`
     delivery could show a successful attempt that finished after the cancel.
   - C. A "cancel requested" flag honoured at finish. Precise, but a new column and a seventh
     pseudo-state for a rare need.
6. **Cancelling a delivery that is already `cancelled`.**
   - A. `200` with the delivery unchanged — **recommended**. Idempotent like
     `POST /endpoints/{id}/revoke`; a double click or a client retry is not an error.
   - B. `409` like every other non-cancellable status (the literal reading of `docs/api.md`:
     "only `pending` / `retry_scheduled`; else `409`"). Simpler rule, noisier for clients.
7. **A destination host that cannot be resolved at send time.**
   - A. Keep the current spec: `permanent_error` / `url_rejected` → `dead_letter` /
     `destination_rejected` on the first occurrence. No spec change, but one DNS hiccup
     dead-letters a delivery while a `503` gets five tries, and it contradicts the classification
     table in `docs/reliability.md` (the acceptance criteria of this change).
   - B. `retryable_error` / `dns_error`, retried with backoff; still no request sent for that
     attempt; a host resolving to a non-public address stays permanent — **recommended**.
   - If A is chosen: drop the `dns_error` row and the "Host no longer resolves" edit from the
     `delivery-dispatch` delta, and fix the doc table instead.
