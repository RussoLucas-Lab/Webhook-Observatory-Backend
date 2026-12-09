## Context

Today nothing is ever deleted. The tables involved, and how they are linked:

| Table | Link | On delete of the parent | Index on the link |
|---|---|---|---|
| `events` | `endpoint_id` → `ingest_endpoints` | no action (endpoints are never deleted) | `ix_events_endpoint_id_received_at_id` |
| `deliveries` | `event_id` → `events` | **CASCADE** (migration `0006`) | `ix_deliveries_event_id_created_at_id` |
| `delivery_attempts` | `delivery_id` → `deliveries` | **CASCADE** (migration `0006`) | `uq_delivery_attempts_delivery_id_attempt_number` |

Deduplication has no table of its own: a provider id lives in `events.external_event_id`, under the
partial unique index `uq_events_external_event_id_endpoint_id` (ADR-0011). Deleting an event frees
its id.

Delivery statuses (`app/deliveries/models.py::DeliveryStatus`, and the CHECK
`completed_iff_terminal`):

| Status | Terminal? | Can it change again? |
|---|---|---|
| `pending` | no | → `processing`, `cancelled` |
| `processing` | no | → `succeeded`, `retry_scheduled`, `dead_letter` (finish or lease recovery) |
| `retry_scheduled` | no | → `processing`, `cancelled` (pauses indefinitely on a disabled destination) |
| `succeeded`, `dead_letter`, `cancelled` | **yes** (`completed_at` set) | never. A replay is a **new** row |

So, for an event, the set of non-terminal deliveries can only *grow* through two paths: ingest
(only for a brand-new event, never an old one) and **replay** (any stored event, any time). That
second path is the only real concurrency problem in this change (D4).

The worker (`app/worker/__main__.py::run`) is one asyncio loop: claim (TX1), send concurrently, finish
(TX2), wait `WORKER_POLL_INTERVAL_SECONDS` unless the batch was full. It owns a stop event, an
engine and a sessionmaker, and already serves metrics (ADR-0013) and logs JSON (ADR-0012).

`.env.example`, `docs/security.md` and `docs/dev-environment.md` mention `DEFAULT_RETENTION_DAYS=7`,
which `app/config.py` does not read (`extra="ignore"`).

Constraints: PostgreSQL is the only stateful dependency (ADR-0001); no transaction open during
anything slow; nothing sensitive in logs or metrics; the developer is learning, so the locking must
be explainable in a few sentences.

## Goals / Non-Goals

**Goals:**

- Delete events older than `RETENTION_DAYS`, with their deliveries and attempts, without ever
  deleting an event that still has work in progress.
- Short transactions, bounded by `RETENTION_BATCH_SIZE`, that never block the delivery queue.
- Correct with several worker replicas and with concurrent replays, without new infrastructure.
- One log record and one counter per sweep, no payloads.
- A test for every spec scenario, run against the real PostgreSQL.

**Non-Goals:** see the proposal. In short: no per-project retention, no admin trigger or preview, no
archiving, no partitioning, no auto-cancel of paused deliveries.

## Decisions

### D1. What "expired" means

An event is **expired** when `received_at < now() - RETENTION_DAYS days`, with `now()` taken from
the **database** clock (as for `next_attempt_at` and leases), and strict `<`: an event exactly at
the boundary is kept.

An expired event is **deletable** when none of its deliveries is `pending`, `processing` or
`retry_scheduled`. Events with no delivery at all (no linked destination at ingest time) are
deletable. Events of revoked or disabled endpoints follow the same rule (`docs/domain.md` already
says "kept until retention").

`dead_letter` is terminal, so an old dead-lettered event **is deleted** and can no longer be
replayed (Open Question 5). The `webhook_deliveries_dead_letter` gauge drops accordingly.

### D2. Child rows: rely on the existing `ON DELETE CASCADE`

Deleting the `events` row lets PostgreSQL delete its `deliveries`, and those deliveries'
`delivery_attempts`, in the same statement. Both foreign keys are indexed, so the cascade is index
lookups, not scans.

Alternative: explicit `DELETE FROM delivery_attempts …; DELETE FROM deliveries …; DELETE FROM
events …`. Three statements that must agree on the same id set, and the cascade already exists and is
documented in `docs/data-model.md` as being "used by retention". Rejected.

**No migration.** The sweep needs: a range scan on `received_at` (`ix_events_received_at_id`,
scanned backwards for ascending order), the per-event delivery check (`ix_deliveries_event_id_…`,
leading column `event_id`) and the cascades (both FK indexes). All exist. Task 9.3 confirms with
`alembic check` and an `EXPLAIN` on a seeded database.

Measured during apply: candidates come from `ix_events_received_at_id`, but the unfinished-delivery
check is a sequential scan of `deliveries` once per batch, not the event index (see ADR-0014).

### D3. One batch: lock, then re-check, then delete (one transaction)

```sql
-- Statement 1: pick and lock candidates. Rows another transaction holds are skipped.
SELECT e.id
FROM events e
WHERE e.received_at < now() - make_interval(days => :retention_days)
  AND NOT EXISTS (
      SELECT 1 FROM deliveries d
      WHERE d.event_id = e.id
        AND d.status IN ('pending', 'processing', 'retry_scheduled')
  )
ORDER BY e.received_at, e.id
LIMIT :batch_size
FOR UPDATE OF e SKIP LOCKED;

-- Statement 2: delete them, re-checking with a fresh snapshot now that we hold the locks.
DELETE FROM events e
WHERE e.id = ANY(:candidate_ids)
  AND NOT EXISTS (
      SELECT 1 FROM deliveries d
      WHERE d.event_id = e.id
        AND d.status IN ('pending', 'processing', 'retry_scheduled')
  )
RETURNING e.id;

COMMIT;
```

Why two statements and not one `DELETE … WHERE id IN (SELECT … FOR UPDATE SKIP LOCKED)`: under READ
COMMITTED a single statement evaluates `NOT EXISTS` on the snapshot taken when the statement
**started**, and only then locks the row. A replay that commits in between is invisible to that
snapshot, and its new `pending` delivery would be cascaded away right after the API answered `201`.
In two statements, statement 2 takes a **new** snapshot *after* the locks are held. From that moment
no new delivery can reference the event (inserting one needs a `KEY SHARE` lock on the event, which
conflicts with our `FOR UPDATE`), so the re-check is final. An event that fails the re-check is
just unlocked at commit and reconsidered next sweep.

The shared non-terminal status list is one constant in `app/worker/retention.py`, with a unit test
comparing it to `DeliveryStatus` minus the three terminal values, so a new status cannot be silently
treated as terminal.

**Transaction boundaries.** One transaction per batch: lock + delete + cascade + commit, typically a
few milliseconds for 500 events. Nothing else happens inside it (no network, no logging that
could block). Between batches the locks are released, so ingest, claims and API reads interleave.

**Ordering** by `received_at, id` deletes oldest first; the `id` tiebreak keeps batches
deterministic for tests.

### D4. Locking handshake with replay

`app/deliveries/service.py::replay` reads the event's project with a plain `SELECT`, then locks the
destination `FOR SHARE`, then inserts. Change: the first read locks the event row
**`FOR KEY SHARE OF events`** (the weakest row lock, the same one the foreign key check takes on
insert anyway; it does not block other replays, ingest, or reads).

| Order | What happens |
|---|---|
| Replay locks the event first | Statement 1 skips it (`SKIP LOCKED`). The next sweep sees the committed `pending` replay and keeps the event |
| Sweep locks the event first | Replay's locking read waits. When the sweep commits, the row is gone and the read returns nothing → `404` (existing "unknown event" path). If the sweep rolls back, the replay proceeds |
| Replay committed before statement 2 | Statement 2's snapshot sees the `pending` delivery → event kept |

Alternative A: leave replay as it is and map the foreign-key `IntegrityError` to `404`. That fixes
the `500` but not the lost-replay window of the single-statement form. Alternative B: serialize with
a table lock or advisory lock. Heavier and blocks unrelated work. See Open Question 6.

The ingest duplicate loop in `app/events/service.py` already retries once when a conflicting event
vanishes between `INSERT … ON CONFLICT` and the follow-up `SELECT`; only its comment changes ("nothing
does yet (`add-retention` will)" → retention).

Other writers, checked:

- **Claim / recovery / finish** only touch non-terminal deliveries, whose events are never deleted.
  A stale worker finishing after its delivery was recovered to `dead_letter` *and* the event was
  deleted updates 0 rows and logs `delivery.lease_lost`, as today.
- **Cancel** locks a delivery `FOR UPDATE`; a cascade on the same row waits a few milliseconds, or
  the cancel finds no row and answers `404`.

### D5. Several workers: `SKIP LOCKED`, no advisory lock

Two workers sweeping at once lock disjoint candidate sets in statement 1, so they share the work
and never wait for each other. This is the same pattern as the delivery claim (ADR-0001, ADR-0008).

Alternative: `pg_try_advisory_lock(<constant>)` so only one worker sweeps at a time. It adds a
magic number and a session-level lock that must be released on every path, for no benefit here.
See Open Question 4.

### D6. How it runs in the worker: a second task, same process

```python
# app/worker/__main__.py::run (sketch)
async with asyncio.TaskGroup() as tasks:
    tasks.create_task(_dispatch_loop(...))          # the existing while-loop, moved as is
    if settings.retention_days:
        tasks.create_task(run_retention(sessionmaker, settings, stop))
    else:
        logger.info("retention.disabled")
```

```python
# app/worker/retention.py (sketch)
async def run_retention(sessionmaker, settings, stop) -> None:
    while not stop.is_set():
        await sweep(sessionmaker, settings, stop)     # never raises
        await wait_for_stop(stop, settings.retention_interval_seconds)

async def sweep(sessionmaker, settings, stop) -> int:
    started, deleted = time.perf_counter(), 0
    try:
        while not stop.is_set():
            async with sessionmaker() as session:
                locked, removed = await delete_batch(session, settings.retention_days,
                                                     settings.retention_batch_size)
            deleted += removed
            EVENTS_DELETED.inc(removed)               # after the commit
            if locked < settings.retention_batch_size:
                break
    except Exception as exc:
        logger.warning("retention.failed", extra={"error_type": type(exc).__name__,
                                                  "deleted_count": deleted})
        return deleted
    logger.info("retention.completed", extra={"deleted_count": deleted,
                                              "duration_ms": elapsed_ms(started)})
    return deleted
```

- **First sweep at start-up**, then every `RETENTION_INTERVAL_SECONDS` measured from the end of the
  previous sweep. Restarting the worker is therefore the demo trigger (Open Question 7).
- **Never delays delivery**: it is a separate task with its own pooled connection; the dispatch
  loop does not wait for it.
- **Never kills the worker**: `sweep` catches everything, logs `retention.failed` with the exception
  *class* only (its text could hold a DSN), and the loop tries again next interval. Batches already
  committed stay deleted. The broad `except` is deliberate and commented.
- **Shutdown**: the stop flag is checked between batches, so a stop request lets the current batch
  commit and ends the sweep; the interval wait wakes at once (`_wait_for_stop` moves to a shared
  helper). `worker.stopping` is logged after both tasks return, and the engine is disposed after
  that.
- **Loop end**: a sweep stops when statement 1 locked fewer than `RETENTION_BATCH_SIZE` rows (no more
  candidates, or the rest are locked by someone else). Counting *locked* rather than *deleted* rows
  avoids an endless loop when re-checks reject a full batch.

Alternatives (Open Question 3): run the sweep inline in the dispatch loop between claims (simpler,
but a long first sweep on a big table would hold up deliveries), or a separate Compose service /
`python -m app.retention` run by an external scheduler (one more moving part to deploy and monitor).

### D7. Configuration

| Setting | Type | Default | Valid | Meaning |
|---|---|---|---|---|
| `RETENTION_DAYS` | int | `7` | `0`, or `1`–`3650` | Age in days after which an event is deleted. `0` disables retention |
| `RETENTION_INTERVAL_SECONDS` | int | `3600` | `60`–`86400` | Wait between the end of a sweep and the start of the next |
| `RETENTION_BATCH_SIZE` | int | `500` | `1`–`10000` | Most events locked and deleted per transaction |

Validated in `app/config.py` like the other worker settings; an invalid value refuses start-up with
an error naming the variable (both processes load the same settings; the API ignores them).
`.env.example` replaces `DEFAULT_RETENTION_DAYS=7` with the three lines and comments. `0` to disable
mirrors `WORKER_METRICS_PORT=0`.

The upper bound of 3650 days is a guard against typos (`RETENTION_DAYS=36500`), not a product rule.
The 60 s interval minimum stops an accidental busy loop; tests call `sweep()` directly and do not
need shorter intervals.

### D8. Observability

Log events (worker, no ids, no body, no header):

| `message` | Level | Members | When |
|---|---|---|---|
| `retention.completed` | INFO | `deleted_count`, `duration_ms` | Every finished sweep, including `deleted_count` `0` (it doubles as proof the job runs) |
| `retention.failed` | WARNING | `error_type`, `deleted_count` (committed before the failure) | A batch raised |
| `retention.disabled` | INFO | — | Once at start-up when `RETENTION_DAYS=0` |

`deleted_count` is a new member of the fixed field set (`app/logging_config.py::DETAIL_FIELDS`,
`structured-logging` spec, `docs/observability.md`). Ids of deleted events are **not** logged:
thousands of lines per sweep for no operational value.

Metric (worker target, ADR-0013): `webhook_events_deleted_total`, counter, **no labels**,
incremented by the number of events deleted by each committed batch (cascaded deliveries and attempts
are not counted). Exported at `0` from process start like the other families. Alternatives such as a
`webhook_retention_runs_total{result}` counter or a last-success timestamp gauge are possible future
changes (Open Question 8).

### D9. One new ADR

`docs/decisions/0014-retention.md`: sweep in the worker as a second task; `ON DELETE CASCADE`;
two-statement lock-then-recheck batches with `SKIP LOCKED` instead of an advisory lock; replay locks
the event `FOR KEY SHARE`; events with non-terminal deliveries are kept, dead-lettered ones are not.

### D10. Tests

Integration tests against PostgreSQL (`tests/integration/test_retention.py`), seeding events with
an explicit `received_at` in the past and calling `sweep()` / `delete_batch()` directly with a
`Settings` copy. Concurrency tests use two real sessions:

- *replay holds the lock*: a session runs `SELECT … FOR KEY SHARE` on the event and stays open →
  `delete_batch` returns `locked` `0` and the event survives;
- *sweep holds the lock*: a session runs statement 1 and stays open → a replay request on the API
  client blocks; commit the delete → the replay answers `404` and no orphan delivery exists;
- *two sweeps*: two sessions run statement 1 concurrently → disjoint id sets.

Worker-level tests (start-up sweep, disabled, failure isolation, shutdown) run `run()` as the
existing worker tests do. Log assertions reuse the capture helpers of `test_worker_logging.py`;
counter deltas reuse `metrics_helpers.py`.

## Risks / Trade-offs

- [Events whose delivery is paused on a disabled destination are kept forever] → Documented in
  `docs/reliability.md`; the operator cancels the delivery (then the event expires normally).
  Auto-cancelling is a possible future change.
- [A dead-lettered event older than `RETENTION_DAYS` can no longer be replayed] → Documented; the
  default 7 days leaves time to fix and replay. Operators who need longer raise `RETENTION_DAYS`.
- [`RETENTION_DAYS` shorter than a provider's own retry window lets a late provider retry be stored
  again, because its id was freed] → Documented next to the setting; keep `RETENTION_DAYS` at least
  as long as the longest provider retry window (Stripe retries for up to 3 days).
- [First sweep after enabling on a large table deletes many batches back to back] → Each batch is
  short and commits; the dispatch loop runs in parallel. Dead tuples are left to autovacuum.
- [Many expired-but-kept events are rescanned by every batch] → Filtered by the indexed
  `NOT EXISTS` before the `LIMIT`; fine at lab scale. Noted in `docs/reliability.md`.
- [A cascade waits on a delivery row locked by a cancel request] → Milliseconds; the cancel then
  answers `404` or the cascade proceeds.
- [The broad `except` in `sweep` could hide a bug] → The record carries `error_type` and repeats every
  interval; tests cover the failure path.
- [One extra pooled connection in the worker during a sweep] → Within the default pool size;
  documented in `docs/architecture.md`.

## Migration Plan

No schema migration. Deploy: add the settings to `.env` (or rely on defaults), rebuild, restart the
worker; the first sweep runs at start-up. Rollback: set `RETENTION_DAYS=0` and restart the worker
(nothing to undo in the schema; deleted events are not recoverable, which is the point).

## Open Questions

**Resolved 2026-12-09:** the developer approved the recommended option for all eight questions.
Specs and tasks already assume those options, so no artifact changed. The options are kept below
as a record of what was considered.

1. **Setting name: `RETENTION_DAYS` or the documented `DEFAULT_RETENTION_DAYS`?**
   "Default" implies a per-project override, which is out of scope. **Recommendation:**
   `RETENTION_DAYS`, and rename the mentions in `.env.example`, `docs/security.md` and
   `docs/dev-environment.md`.
2. **How is retention disabled, and what range is valid?** Options: `RETENTION_DAYS=0`; a separate
   `RETENTION_ENABLED` flag; empty value. **Recommendation:** `0` disables (as
   `WORKER_METRICS_PORT=0`), otherwise `1`–`3650`, default `7`; document that the value should
   exceed provider retry windows.
3. **Where does the sweep run?** (a) a second asyncio task in the worker process; (b) inline in the
   dispatch loop; (c) a separate Compose service or one-shot command run by a scheduler.
   **Recommendation:** (a): no new moving part, and dispatch latency is unaffected.
4. **Coordination between worker replicas?** (a) `FOR UPDATE SKIP LOCKED` on candidate events; (b) a
   PostgreSQL advisory lock so only one worker sweeps; (c) nothing. **Recommendation:** (a): the same
   tool as the queue, no extra lock to manage. (c) is unsafe only in theory but would make
   concurrent sweeps block each other.
5. **Are events with a `dead_letter` delivery deleted?** (a) yes, like every terminal status; (b) no,
   keep them until replayed or cancelled. **Recommendation:** (a): the roadmap says "non-terminal",
   and (b) lets the table grow without bound behind a broken destination.
6. **How is the replay race handled?** (a) replay reads the event `FOR KEY SHARE` + the sweep's
   lock-then-recheck (D3/D4); (b) only map the FK error to `404`; (c) ignore it. **Recommendation:**
   (a): it is the only option where a `201` always means the delivery exists, and it is two small
   code changes.
7. **Timing: defaults and first run?** **Recommendation:** interval `3600` s (min `60`), batch `500`
   (max `10000`), and a first sweep at start-up rather than after one interval (restart = demo
   trigger).
8. **What is logged and counted?** **Recommendation:** one `retention.completed` per sweep even when
   nothing was deleted, `retention.failed` on error, one unlabelled counter
   `webhook_events_deleted_total`. No per-event logs, no run counter or timestamp gauge (possible
   future change).
