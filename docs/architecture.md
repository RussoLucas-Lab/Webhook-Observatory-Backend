# Architecture

## Overview

```mermaid
flowchart LR
    EXT[External sender] -->|POST /ingest/token| API[api<br/>FastAPI]
    OP[Operator / frontend] -->|/api/v1 + API key| API
    API -->|events + deliveries<br/>one transaction| PG[(PostgreSQL)]
    W[worker] -->|claim: FOR UPDATE SKIP LOCKED| PG
    W -->|POST payload| DEST[Destinations]
    W -->|attempts + state| PG
```

Two processes, one database, one codebase:

| Component | Entrypoint | Responsibility |
|---|---|---|
| `api` | `uvicorn app.main:app` | Admin API, ingest endpoint, queries, replay. Never calls destinations. |
| `worker` | `python -m app.worker` | Polls PostgreSQL for due deliveries, sends HTTP requests, records attempts, schedules retries. |
| `db` | PostgreSQL 17 | Source of truth for everything **and** the job queue. |
| `httpbin` | go-httpbin (dev only) | Controllable destination for demos and integration tests. |

Both `api` and `worker` are built from the same Docker image. Workers scale horizontally
(`docker compose up --scale worker=3`) because claiming uses `SKIP LOCKED`.

## Why no Redis / Outbox (for now)

The original design used a Transactional Outbox to publish jobs to Redis Streams. Its purpose is to
avoid losing jobs between a database commit and a publish to another system. If the **deliveries
table itself is the queue**, the job is created in the same transaction as the event, so there is
nothing to lose and nothing to reconcile. See ADR-0001.

Trade-off: polling adds up to `WORKER_POLL_INTERVAL_SECONDS` of latency and some DB load.
That is fine at this scale. Redis Streams can be added later as a *notification* channel without
changing the source of truth.

## Ingest flow

```mermaid
sequenceDiagram
    participant S as Sender
    participant A as api
    participant DB as PostgreSQL
    S->>A: POST /ingest/{token}
    A->>DB: find endpoint by sha256(token), status=active
    A->>A: read body with size limit (413)
    A->>A: filter headers/query
    A->>DB: BEGIN; lock endpoint (FOR SHARE), re-check status (404)
    A->>A: verify HMAC on raw bytes (401) if the endpoint has a secret
    A->>A: read the external event id, if the endpoint names a header for it
    A->>DB: INSERT event ON CONFLICT DO NOTHING
    alt duplicate external event id
        A->>DB: SELECT the stored event; ROLLBACK
        A-->>S: 200 {event_id, status: duplicate}
    else inserted
        A->>DB: INSERT delivery per active linked destination; COMMIT
        A-->>S: 202 {event_id, status: accepted}
    end
```

The ingest path does only fast, local work. It never waits for destinations.

## Delivery flow (worker loop)

```mermaid
sequenceDiagram
    participant W as worker
    participant DB as PostgreSQL
    participant D as Destination
    loop every poll interval
        W->>DB: TX1: recover expired leases, then claim due deliveries (SKIP LOCKED), set processing + lease,<br/>attempt_count += 1, insert attempt(started)
        W->>W: validate URL safety (resolve DNS, reject private IPs)
        W->>D: POST raw body + idempotency headers (timeout, no redirects)
        D-->>W: response / error
        W->>DB: TX2: finish attempt; set succeeded / retry_scheduled / dead_letter<br/>WHERE id = ? AND status = 'processing' AND attempt_count = ?
    end
```

Key points (details in [reliability.md](reliability.md)):

- The HTTP call happens **between** two short transactions — never inside one.
- TX2 is guarded by `attempt_count`: if the lease expired and another worker re-claimed the delivery,
  the stale worker's update matches 0 rows and is discarded.
- Deliveries of disabled destinations are not claimed (rule 6 in [domain.md](domain.md)).
- Concurrency inside one worker: claim up to `WORKER_BATCH_SIZE` deliveries, send them all with
  `asyncio.gather`, wait for the batch, claim again at once if it was full (else wait the poll interval).
- The worker runs two tasks: this loop and the [retention sweep](reliability.md#retention)
  (ADR-0014), which uses one more pooled connection while it runs and never delays a delivery.
- Graceful shutdown: on SIGTERM stop claiming, let in-flight attempts finish (bounded by timeout).
  Compose sets `stop_grace_period: 45s` on the worker, longer than the longest attempt.

## Code layout

```text
app/
├── main.py              # FastAPI app factory, routers, exception handlers
├── config.py            # Settings (pydantic-settings)
├── db.py                # async engine, session dependency, Base
├── errors.py            # problem+json helpers
├── logging_config.py    # JSON formatter, process logging setup (ADR-0012)
├── log_context.py       # ids bound to the log records of a request or attempt
├── request_id.py        # X-Request-ID middleware
├── logging_filters.py   # ingest path redaction in the access log
├── auth.py              # admin API key
├── pagination.py        # keyset cursor pagination
├── crypto.py            # Fernet encryption of stored secrets
├── url_safety.py        # SSRF checks, shared by the API and the worker
├── metrics/             # definitions.py (metric objects, shared), service.py + router.py (API only)
├── projects/            # router.py, schemas.py, service.py, models.py
├── endpoints/           # same files, plus tokens.py (generation, hashing)
├── destinations/        # destinations and endpoint ↔ destination routes
├── events/              # includes ingest router; signatures.py (HMAC), dedup.py, redaction.py
├── deliveries/          # deliveries and attempts: models, read API, cancel, replay
└── worker/
    ├── __main__.py      # loop, signals, per-delivery processing, metrics port (ADR-0013)
    ├── claim.py         # SQL for claiming / finishing (ADR-0008)
    ├── sender.py        # HTTPX client, request building, URL check + auth decrypt
    ├── results.py       # attempt result classification, excerpt (pure functions)
    ├── retry.py         # backoff + retry decision (pure functions)
    ├── retention.py     # deletes expired events (ADR-0014)
    └── timing.py        # a wait that a stop request interrupts
migrations/              # Alembic
tests/{unit,integration}/
docs/  openspec/
compose.yaml  Dockerfile  pyproject.toml  uv.lock  .env.example
```

Middleware, outermost first: Starlette's server error handler (unhandled errors → `500`),
`RequestIdMiddleware`, `CORSMiddleware` (only with `CORS_ORIGINS`), then routing. So preflight
answers get a request id, while the unhandled `500` is built outside both middlewares.

Keep modules flat. Don't create layers (repositories, interfaces) until there is duplication to remove.

## Frontend

A separate repository consumes this API. Implications for the backend:

- The OpenAPI schema is the contract; keep response models explicit and stable.
- CORS origins come from `CORS_ORIGINS` (empty by default).
- The admin API key is the only credential; the frontend will be a local/operator tool.
