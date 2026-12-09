## Why

Every webhook is stored forever today: the raw body (up to 1 MiB), its headers, its deliveries and
every attempt with a response excerpt. The `events` table only grows, so disk use, backup size and
the amount of possibly sensitive third-party data kept all grow with it. `docs/security.md` already
promises "a periodic job (later change) deletes events older than `DEFAULT_RETENTION_DAYS`", and
the schema was prepared for it (`ON DELETE CASCADE` from `events` to `deliveries` to
`delivery_attempts`). This is the last operational item of Phase 3 in `docs/roadmap.md`.

The name and scope come from `docs/roadmap.md`: "Periodic cleanup in the worker; configurable days;
skips events with non-terminal deliveries." Two points are called out instead of being decided
silently:

- The documented variable `DEFAULT_RETENTION_DAYS` (already in `.env.example`, read by nothing)
  becomes `RETENTION_DAYS`: there is no per-project override to be a "default" for (Open
  Question 1).
- Replay reads the event and then inserts a delivery. Once events can disappear, those two steps
  can race with the cleanup, so replay gets a small locking change to stay correct (Open
  Question 6).

## What Changes

- **A retention sweep in the worker.** Every `RETENTION_INTERVAL_SECONDS` (and once at start-up),
  the worker deletes events whose `received_at` is more than `RETENTION_DAYS` days before the
  database's current time. Deletion cascades to the event's deliveries and their attempts.
- **Events with unfinished work are kept.** An event is skipped while any of its deliveries is
  `pending`, `processing` or `retry_scheduled`. Only events whose deliveries are all terminal
  (`succeeded`, `dead_letter`, `cancelled`), or that have no delivery at all, are deleted. A skipped
  event is reconsidered on the next sweep.
- **Bounded batches.** Each sweep deletes in batches of at most `RETENTION_BATCH_SIZE` events, one
  short transaction per batch, until a batch comes back short. A stop request ends the sweep
  between batches.
- **Safe with several workers.** Candidate events are locked with `FOR UPDATE SKIP LOCKED`, the
  same tool the queue uses, so two workers sweeping at once delete disjoint sets and never wait on
  each other. No advisory lock, no leader election.
- **Retention never delays delivery.** The sweep runs as its own task beside the dispatch loop in
  the worker process, with its own connection; a failed sweep logs a warning and the worker keeps
  delivering.
- **Replay stays correct under deletion.** Replay locks the event row (`FOR KEY SHARE`) when it reads
  it. A replay either commits first (the sweep then skips the event, which now has a `pending`
  delivery) or waits for the deletion and answers `404`. It never answers `201` for a delivery that
  is then deleted, and never fails with `500`.
- **Observability.** One `retention.completed` log record per sweep with the number of deleted
  events and the duration; `retention.failed` (`WARNING`, `error_type`) on failure. A new worker
  counter `webhook_events_deleted_total` (no labels). No id, body or header is logged.
- **New settings** `RETENTION_DAYS` (default `7`, `0` disables retention), `RETENTION_INTERVAL_SECONDS`
  (default `3600`) and `RETENTION_BATCH_SIZE` (default `500`), validated at start-up.
- **No migration, no new dependency, no new service, no API route change.** The cascade foreign
  keys and the indexes the sweep needs (`events(received_at DESC, id DESC)`,
  `deliveries(event_id, …)`, `delivery_attempts(delivery_id, …)`) already exist.

Eight decisions with real trade-offs are listed as Open Questions in `design.md`, each with options
and a recommendation. The specs and tasks assume the recommended options. Nothing gets implemented
until the developer confirms them.

Non-goals (explicitly out of scope):

- Per-project or per-endpoint retention periods (would need a column and an API change).
- An admin route to trigger a sweep or to preview what would be deleted.
- Archiving or exporting events before deletion; soft deletes.
- Deleting projects, endpoints or destinations (they are revoked or disabled, never deleted).
- Retention by size or count instead of age.
- Reporting how many expired events were *skipped* (needs an extra query per sweep).
- Automatically cancelling deliveries that pause forever on a disabled destination: their events
  are kept until an operator cancels them (see design, Risks).
- `VACUUM` tuning or table partitioning by `received_at`.

## Capabilities

### New Capabilities
- `data-retention`: what the periodic cleanup deletes and when: the age rule, the non-terminal
  skip rule, cascading to deliveries and attempts, disabling it, batching, behavior with several
  workers, failure and shutdown behavior, and what it logs and counts.

### Modified Capabilities
- `app-configuration`: new requirement "Retention settings are validated" for `RETENTION_DAYS`,
  `RETENTION_INTERVAL_SECONDS` and `RETENTION_BATCH_SIZE`, listed in `.env.example` (replacing the
  unused `DEFAULT_RETENTION_DAYS` line).
- `metrics`: new requirement "Deleted events are counted" for `webhook_events_deleted_total` on the
  worker's metrics port.
- `structured-logging`: "Application events are named and carry values as members" adds one member,
  `deleted_count`, to the fixed set.
- `replay`: new requirement that a replay racing with the retention sweep either keeps the event
  (`201`) or answers `404`, never leaving a reported delivery that does not exist.
- `event-deduplication`: "An id is remembered for as long as its event is stored" gains a scenario:
  once retention deletes the event, the same id is accepted as a new event.

No requirement changes in `worker-process` (start, idle, shutdown and failure behavior of the
dispatch loop are unchanged; the sweep's own start-up, shutdown and failure behavior is specified in
`data-retention`), `events`, `deliveries` (a deleted event and its deliveries are simply unknown:
`404` on detail, absent from lists, as for any id that does not exist), `delivery-dispatch` or
`event-capture`.

## Impact

- Code:
  - a new module `app/worker/retention.py`: the batch delete statement and the sweep loop;
  - `app/worker/__main__.py`: run the sweep task beside the dispatch loop, share the stop event and
    the engine;
  - `app/deliveries/service.py::replay`: read the event `FOR KEY SHARE`;
  - `app/events/service.py`: the comment above the duplicate retry loop now names retention as the
    concurrent deleter (behavior unchanged);
  - `app/metrics/definitions.py`: `EVENTS_DELETED` counter;
  - `app/logging_config.py`: `deleted_count` in the allowed members;
  - `app/config.py` and `.env.example`: the three settings.
- Database: no migration. Each batch is one `DELETE … WHERE id IN (SELECT … FOR UPDATE SKIP LOCKED
  LIMIT n)` statement (see design). Deleted rows leave dead tuples for autovacuum.
- API: no route, status code or body changes. Events past retention return `404` like any unknown
  id; replaying one returns `404`.
- Infra: none. No new container or dependency.
- Tests: unit tests for the settings; integration tests against PostgreSQL for each
  `data-retention` scenario (age boundary, each delivery status, cascade, batching, two concurrent
  sweeps, replay race, shutdown, failure), the counter, the log records and the dedup scenario.
- Docs: `docs/roadmap.md` (🟨 now, ✅ on archive); `docs/reliability.md` (new § Retention with the
  SQL and the locking handshake with replay); `docs/data-model.md` (§ Deletion); `docs/security.md`
  (§ Data retention: final setting names and behavior); `docs/observability.md` (two log events,
  `deleted_count`, the new counter); `docs/dev-environment.md` (setting names, how to demo a sweep);
  `docs/architecture.md` (the worker runs two tasks); ADR-0011 consequence line is already correct.
  **One new ADR**: `docs/decisions/0014-retention.md` (sweep in the worker, skip-locked batches
  instead of an advisory lock, keep events with non-terminal deliveries, delete dead-letter events).
- Conflicts found between docs, specs and code:
  - `DEFAULT_RETENTION_DAYS` in `.env.example`, `docs/security.md` and `docs/dev-environment.md` is
    not read by `app/config.py`; it is renamed (see Why).
  - The `event-deduplication` spec says an id is remembered "however much time has passed", with an
    example 90 days old. That stays true for a *stored* event; the new scenario makes explicit
    that a deleted event's id is free again (ADR-0011 already says so).
