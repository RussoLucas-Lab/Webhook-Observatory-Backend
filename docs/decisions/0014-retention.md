# ADR-0014: Retention sweep in the worker

- **Status:** accepted
- **Date:** 2026-12-09
- **Related change:** `openspec/changes/archive/2026-12-09-add-retention`

## Context

Nothing was ever deleted: bodies, headers, deliveries and attempts grew without bound, and with
them the amount of third-party data kept. Old events must go, without losing work in progress and
without new infrastructure (ADR-0001).

## Options considered

Where it runs:

1. **A second asyncio task in the worker** — no new moving part; deliveries are not delayed.
2. **Inline in the dispatch loop** — simpler, but a long first sweep holds up deliveries.
3. **A separate service or command run by a scheduler** — one more thing to deploy and monitor.

Several workers:

1. **`FOR UPDATE SKIP LOCKED` on the candidate events** — the queue's own tool; workers share the
   work.
2. **An advisory lock, one sweeper at a time** — a magic number and a lock to release on every
   path, for no benefit.

Replay racing with deletion:

1. **Replay locks the event `FOR KEY SHARE`, the sweep locks then re-checks** — a `201` always
   means the delivery exists.
2. **Only map the foreign key error to `404`** — leaves a window where a created replay is
   cascaded away.

## Decision

- The worker runs the sweep as its own task: at start-up, then `RETENTION_INTERVAL_SECONDS` after
  each sweep ends. `RETENTION_DAYS=0` disables it.
- It deletes events older than `RETENTION_DAYS` (database clock) in batches of
  `RETENTION_BATCH_SIZE`, one short transaction each. `ON DELETE CASCADE` removes deliveries and
  attempts. No migration.
- Each batch is two statements: lock the candidates (`FOR UPDATE SKIP LOCKED`), then delete the
  ones that still have no unfinished delivery.
- Replay reads the event `FOR KEY SHARE`.
- Events with a `pending`, `processing` or `retry_scheduled` delivery are kept. `dead_letter` is
  finished, so those events are deleted.

## Consequences

- A dead-lettered event older than `RETENTION_DAYS` can no longer be replayed.
- A delivery paused on a disabled destination keeps its event until someone cancels it.
- A deleted event's provider id is free again: keep `RETENTION_DAYS` longer than the providers'
  retry windows.
- Measured with `EXPLAIN ANALYZE` on 200,000 events, all with finished deliveries: a batch of 500
  takes about 22 ms. Candidates come from `ix_events_received_at_id`, but PostgreSQL finds the
  unfinished deliveries with a sequential scan of `deliveries`, once per batch, not through the
  `event_id` index. Fine at this scale. Revisit (a partial index on unfinished deliveries) if
  batches get slow on a large table.
- Expired events that are kept are examined again by every batch.
