# ADR-0011: Ingest deduplication by provider event id

- **Status:** accepted
- **Date:** 2026-12-08
- **Related change:** `openspec/changes/archive/2026-12-08-deduplicate-events`

## Context

Providers resend an event when they are not sure it arrived, so the same event could be stored and
forwarded twice. Most send their own event id in a header. PostgreSQL is the only stateful
dependency (ADR-0001), so the memory of known ids lives in the `events` table.

## Options considered

How to detect a repeat:

1. **`SELECT`, then `INSERT`** — a race: two simultaneous requests both see nothing. A unique index
   is needed anyway, and then the first `SELECT` decides nothing.
2. **`INSERT` and catch the unique violation** — correct, but the error aborts the transaction, so it
   needs a savepoint and an inspection of which constraint failed: exceptions for an expected case.
3. **Advisory or row lock, then `SELECT` and `INSERT`** — re-implements what the index already does.
4. **`INSERT … ON CONFLICT DO NOTHING`** on a unique index — one statement, the database arbitrates.

## Decision

- The key is (endpoint, id). The id comes from one header named by the endpoint's `event_id_header`;
  no header configured means no deduplication.
- A unique **partial** index `(external_event_id, endpoint_id) WHERE external_event_id IS NOT NULL`
  is the arbiter, with option 4. The conflict target is spelled out, so no other violation can pass
  for a duplicate. A concurrent second insert waits for the first transaction: commit → duplicate,
  rollback → it inserts. The follow-up `SELECT` relies on `READ COMMITTED`.
- **When in doubt, store.** An absent, empty, repeated or over-long (> 255) id means "no id". A missed
  duplicate costs one extra copy, which at-least-once delivery already allows; a false duplicate
  silently loses a webhook.
- Duplicates are judged last: token (`404`), size (`413`), signature (`401`), duplicate. Only a
  sender that may post learns whether an id is known.
- The answer is `200` with `event_id`, `status: duplicate` and the stored `received_at`. A `4xx`
  would make providers keep retrying; `202` would promise processing that will not happen.
- First one wins: bodies are not compared. Nothing about a duplicate is stored, only logged.
- An id is remembered as long as its event is stored. Changing or clearing the setting rewrites
  nothing.
- The header may not be one whose value is stored redacted, nor the endpoint's `signature_header`:
  both would put a hidden value in clear into `external_event_id`.

## Consequences

- ➕ Exactly one event, and one set of deliveries, per id and endpoint, under any concurrency.
- ➕ Ids first in the index, so it also serves `GET /events?external_event_id=…` with or without
  `endpoint_id`. `EXPLAIN` on 5,000 events shows an index scan on it in both cases.
- ➖ A provider that reuses an id for a different event loses the second one.
- ➖ Events stored before the setting have no id; a resend of one is stored once more.
- ➖ A duplicate holds a pooled connection while it waits for the first request's short transaction.
- This makes *ingest* idempotent per provider id. Delivery stays at-least-once (ADR-0002).
- When retention deletes events, their ids become free again.
