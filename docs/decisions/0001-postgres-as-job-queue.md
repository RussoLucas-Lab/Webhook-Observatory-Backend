# ADR-0001: PostgreSQL as source of truth and job queue

- **Status:** accepted
- **Date:** 2026-12-03

## Context

Accepted events must be forwarded asynchronously and survive crashes. The original proposal used a
Transactional Outbox table, a dispatcher process and Redis Streams with consumer groups. That is four
moving parts (outbox, dispatcher, Redis, workers) and a consistency problem between two stores.

## Options considered

1. **Outbox + Redis Streams** — realistic at scale, fast wake-up; but more services, two sources of
   state, duplicate-publish handling, reconciliation logic.
2. **Celery/RQ** — familiar, but hides the mechanics we want to learn and still needs a broker.
3. **`deliveries` table as the queue** — workers claim rows with `SELECT … FOR UPDATE SKIP LOCKED`
   and a lease; deliveries are inserted in the same transaction as the event.

## Decision

Option 3. PostgreSQL is the single stateful dependency. There is no outbox because there is no second
system to publish to: the job and the event commit atomically.

## Consequences

- ➕ No lost or orphaned jobs by construction; one place to inspect state; simpler Docker setup.
- ➕ Still teaches the core lessons: leases, at-least-once, idempotency, concurrent workers.
- ➖ Polling adds latency (≤ poll interval) and steady small DB load.
- ➖ Not suited to very high throughput — irrelevant for this project.
- Revisit with `dispatch-with-redis-streams` (Redis as a wake-up channel only) or `LISTEN/NOTIFY`
  if latency matters or as a learning exercise.
