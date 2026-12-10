# Product

## What it is

Webhook Observatory is a backend that:

1. exposes unique **ingest URLs** that external services can send webhooks to;
2. **stores** every accepted request (raw body + safe metadata) for inspection;
3. **forwards** each event to one or more configured HTTP **destinations** in the background;
4. records every **delivery attempt**, retries transient failures with exponential backoff,
   and parks exhausted deliveries in a **dead-letter** state;
5. lets the operator **replay** any event to a destination.

It is a personal backend-engineering lab. The goal is to practice real problems — asynchronous
processing, at-least-once delivery, idempotency, retries, crypto verification, safe outbound HTTP —
in a codebase small enough to understand completely.

## Problems it answers

- Did my endpoint receive the request? What headers and body were sent?
- Was the signature valid?
- Did the destination respond? How many attempts were made and why did they fail?
- What happened while the destination was down?
- Can I re-send this event to reproduce or fix a problem?
- How do I avoid storing the same provider retry twice?

## Users

| Actor | Needs |
|---|---|
| Operator (the single admin) | Create projects, endpoints and destinations; inspect events; investigate failures; replay |
| External sender | A fast, predictable response (`202`) |
| Destination service | Receives forwarded events with stable idempotency headers |
| Worker (internal) | Claims and executes deliveries safely and recoverably |

There is a single operator authenticated with an admin API key (ADR-0003).

## Scope

### MVP — capture and inspect

- Projects and ingest endpoints (create, disable, revoke; token shown once).
- Receive `POST /ingest/{token}`; store raw body, filtered headers/query, source IP, timestamps.
- Body size limit (`413`).
- List/filter events (endpoint, date range) with cursor pagination; event detail.
- OpenAPI docs, Docker Compose, automated tests.

### V1 — deliveries (demo-ready)

- Destinations (CRUD, URL safety validation, optional auth header, timeout, max attempts).
- Link endpoints to destinations.
- One delivery per active linked destination, created in the same transaction as the event.
- Worker service that claims deliveries from PostgreSQL, sends them, records attempts.
- Retry classification, exponential backoff with jitter, `Retry-After`, dead-letter.
- Cancel pending deliveries. Replay an event to a destination.
- Optional HMAC verification per endpoint. Optional deduplication by provider event ID header.

### V1.x — operations (implemented)

- Structured JSON logs with correlation IDs, Prometheus `/metrics`.
- Retention job (default 7 days).

### Later

- Redis Streams as a dispatch channel (learning change), OpenTelemetry traces.
- Rate limiting and quotas, audit log.
- Frontend (separate repository).

### Out of scope

- Exactly-once end-to-end delivery (impossible in general; we offer at-least-once + idempotency keys).
- Multi-tenancy, user accounts, high availability, every provider's signature format.

## Success criteria

The V1 is demo-ready when the operator can: create an endpoint, send it a webhook, inspect the event,
forward it to a test destination, force failures, watch retries happen, and replay it successfully.

## Demo scenario

Uses the `httpbin` container from Docker Compose as the destination.

1. Create project `Demo Payments` and an ingest endpoint; copy the ingest URL.
2. Create destination `http://httpbin:8080/status/500` and link it to the endpoint.
3. `POST` the sample payload below to the ingest URL → `202` with `event_id`.
4. Inspect the event: body, filtered headers, received time.
5. Watch the delivery fail and get `retry_scheduled` with growing `next_attempt_at`.
6. After the last attempt the delivery is `dead_letter` (reason `max_attempts_exhausted`).
7. Change the destination URL to `http://httpbin:8080/status/200`.
8. Replay the event → new delivery `succeeded`. Show the attempt history of both.

Two ways to run it: step by step in the Bruno collection ([`bruno/demo/`](../bruno/demo/)), or in
one go with [`scripts/v1_demo.py`](../scripts/v1_demo.py).

```json
{
  "id": "evt_demo_001",
  "type": "payment.updated",
  "created_at": "2026-01-15T12:30:00Z",
  "data": { "payment_id": "pay_12345", "status": "approved", "amount": 1499.90, "currency": "ARS" }
}
```

Use only fictitious data in demos and screenshots.

## Public description (GitHub)

> Webhook Observatory is a backend engineering project built with Python and FastAPI to capture,
> inspect, forward and replay webhook events. It explores at-least-once delivery with a
> PostgreSQL-backed job queue, retries with exponential backoff, idempotency, HMAC verification,
> SSRF-safe outbound requests and observability.

Only describe features publicly once they are implemented.
