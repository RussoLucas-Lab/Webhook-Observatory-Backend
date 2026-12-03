# ADR-0002: At-least-once delivery with idempotency keys

- **Status:** accepted
- **Date:** 2026-12-03

## Context

When a request times out or the connection drops after sending, we can't know whether the destination
processed it. Exactly-once delivery to an external system is not achievable in general.

## Decision

- Promise **at-least-once**: retry on ambiguous failures.
- Send `Idempotency-Key: <delivery_id>` (stable across retries of the same delivery) plus event id,
  delivery id and attempt number headers so destinations can deduplicate.
- A crashed/abandoned attempt counts toward `max_attempts`.
- Replays are new deliveries with new idempotency keys (intentional re-processing).

## Consequences

- ➕ Honest, well-understood guarantee; simple worker logic.
- ➖ Destinations may see duplicates and must be idempotent; documented in the API docs.
- The attempt number is never used as the idempotency identity.
