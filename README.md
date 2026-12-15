# Webhook Observatory — backend

Receives webhooks on unique URLs, stores them byte for byte for inspection, and forwards them to
HTTP destinations with retries, a dead-letter state and manual replay. This repository holds the
REST API and the worker; the frontend lives in a separate repository and uses the OpenAPI contract.

A backend-engineering project in Python 3.13 and FastAPI, built to be small, coherent, secure and
easy to demo.

![Terminal recording of scripts/v1_demo.py: a delivery fails with 500, is retried with growing delays, ends in dead letter, and succeeds after the URL is fixed and the event is replayed](docs/assets/demo-run.gif)

## What it demonstrates

- **PostgreSQL as the job queue.** The `deliveries` table is the queue: workers claim rows with
  `SELECT … FOR UPDATE SKIP LOCKED` and a lease, so the event and its delivery jobs are created in
  one transaction. No Redis, no outbox.
- **At-least-once delivery**: retries with exponential backoff, jitter and `Retry-After`, a
  dead-letter state with reasons, recovery of expired leases, cancel, and replay to a destination.
  Every request carries an idempotency key.
- **No transaction across the network.** The worker commits before calling a destination and
  records the result in a second, short transaction.
- **Safe ingest**: secret ingest URLs stored as SHA-256 hashes, size limits, raw body stored
  byte-exact, sensitive headers redacted, optional HMAC verification over the raw bytes, optional
  deduplication by the provider's event id.
- **Safe outbound requests**: SSRF checks on save and before every attempt (DNS resolved,
  non-public IPs rejected), no redirects, and stored credentials encrypted with Fernet.
- **Operations**: JSON logs with request correlation, Prometheus metrics for the API and the
  worker, and a retention sweep.
- **Spec-driven development**: each feature went through an [OpenSpec](openspec/) change with
  requirements and scenarios. Every scenario maps to tests (about 1,150), and CI runs them against
  PostgreSQL.

## Architecture

```mermaid
flowchart LR
    EXT[External sender] -->|POST /ingest/token| API[api<br/>FastAPI]
    OP[Operator / frontend] -->|/api/v1 + API key| API
    API -->|events + deliveries<br/>one transaction| PG[(PostgreSQL)]
    W[worker] -->|claim: FOR UPDATE SKIP LOCKED| PG
    W -->|POST payload| DEST[Destinations]
    W -->|attempts + state| PG
```

Two processes built from one image, plus one database. The API never calls destinations, and
workers scale horizontally (`docker compose up --scale worker=3`). Details:
[architecture](docs/architecture.md), the
[delivery state machine](docs/domain.md#delivery-state-machine) and
[reliability](docs/reliability.md).

## Run locally

Requirements: Docker Desktop. [uv](https://docs.astral.sh/uv/) is optional, for editor support.

```powershell
copy .env.example .env
docker compose up -d --build
docker compose run --rm api alembic upgrade head
curl.exe localhost:8000/health        # {"status":"ok"}
```

- API docs (Swagger UI): http://localhost:8000/docs
- Demo destination (go-httpbin): http://localhost:8080

## Demo

The [demo scenario](docs/product.md#demo-scenario): a webhook arrives, its delivery fails with
`500`, is retried with growing delays and ends in `dead_letter`. After the destination URL is
fixed, a replay succeeds. It needs `ALLOW_PRIVATE_DESTINATIONS=true` (local only, already set in
`.env.example`) and takes about 90 seconds with the retry settings of `.env.example`. Each run
creates a new `Demo Payments` project.

**Unattended**, with checks at every step:

```powershell
Get-Content scripts/v1_demo.py | docker compose exec -T api python -
```

The script never prints the admin key or the ingest token.

**Step by step**, with [Bruno](https://www.usebruno.com) (free desktop API client):

1. Open the collection: *Open Collection* → the `bruno/` folder.
2. Select the `local` environment and set the secret variable `adminApiKey` to the
   `ADMIN_API_KEY` of your `.env`. Bruno keeps secret values on your machine, never in the
   repository.
3. Run the requests in `demo/` in order. Post-response scripts pass ids and the ingest token
   from one request to the next.

The other folders hold one request for every API operation. A test checks that the collection
covers every operation in the OpenAPI document and that no credential is committed. More in
[docs/dev-environment.md](docs/dev-environment.md).

![Bruno with the twelve demo steps and the replayed delivery in status succeeded](docs/assets/bruno-demo.png)

![Bruno showing the attempt history of the failing delivery: each attempt got HTTP 500 and was classified as retryable](docs/assets/delivery-attempts.png)

## Public demo mode

With `DEMO_MODE=true` (off by default) the instance seeds a "Demo Store" with a week of generated
history, and visitors can trigger three webhooks without a key: one that succeeds, one that fails
twice and recovers, and one that ends in dead letter. They choose a scenario; the server writes the
payload. See [docs/deployment.md](docs/deployment.md) and
[ADR-0016](docs/decisions/0016-demo-mode.md).

## API at a glance

The full contract is served at http://localhost:8000/docs (OpenAPI). Every route under `/api/v1`
and `/metrics` requires the admin key; `/health` and `/ingest/{token}` do not.

![Swagger UI listing the endpoints, events, destinations, destination routes and deliveries operations](docs/assets/swagger-ui.png)

<sub>Recordings and screenshots captured on 2026-12-10, from the `polish-docs-and-demo` change.</sub>

## Design highlights

Each key decision is recorded as a short ADR ([index](docs/decisions/README.md)):

| Topic | Decision |
|---|---|
| Queue | [ADR-0001](docs/decisions/0001-postgres-as-job-queue.md): PostgreSQL is the source of truth and the job queue |
| Delivery guarantee | [ADR-0002](docs/decisions/0002-at-least-once-delivery.md): at-least-once delivery, with the delivery id as the idempotency key |
| Claiming work | [ADR-0008](docs/decisions/0008-delivery-claim-and-lease.md), [ADR-0009](docs/decisions/0009-retry-scheduling-and-lease-recovery.md): claim with a lease and fencing, scheduled retries, recovery of expired leases |
| Payload fidelity | [ADR-0004](docs/decisions/0004-store-raw-body.md): the raw body is stored as bytes |
| Security | [ADR-0005](docs/decisions/0005-encrypt-stored-secrets.md) encrypted secrets, [ADR-0006](docs/decisions/0006-outbound-url-safety.md) SSRF protection, [ADR-0010](docs/decisions/0010-hmac-signature-verification.md) HMAC verification |
| API shape | [ADR-0003](docs/decisions/0003-single-admin-api-key.md) a single admin key, [ADR-0007](docs/decisions/0007-keyset-cursor-pagination.md) keyset cursor pagination |
| Operations | [ADR-0011](docs/decisions/0011-ingest-deduplication.md) dedup, [ADR-0012](docs/decisions/0012-structured-logging.md) logs, [ADR-0013](docs/decisions/0013-metrics.md) metrics, [ADR-0014](docs/decisions/0014-retention.md) retention |

## Everyday commands

```powershell
docker compose logs -f api worker
docker compose run --rm api pytest
docker compose run --rm api ruff check . --fix
docker compose run --rm api ruff format .
docker compose down        # keep data
docker compose down -v     # wipe the database
```

Only `app/`, `tests/`, `migrations/`, `alembic.ini` and `bruno/` (read-only, for the collection
test) are mounted into the containers. After changing anything else (dependencies,
`pyproject.toml`, `.env.example`), rebuild with `docker compose up -d --build`.

Without Docker, `uv run pytest` runs the unit tests and skips the ones that need PostgreSQL.

## Logs and metrics

Both processes write JSON lines. Every API response has an `X-Request-ID`. Worker records can be
found by `event_id` or `delivery_id`:

```powershell
$logs = docker compose logs --no-log-prefix api worker |
    Where-Object { $_ -like '{*' } | ForEach-Object { $_ | ConvertFrom-Json } | Sort-Object timestamp
$logs | Where-Object event_id -eq '<event_id>' | Format-Table timestamp, service, message, attempt_number
```

The API serves `GET /metrics` (Prometheus format, admin key required), and the worker serves its
own metrics on `127.0.0.1:9100`:

```powershell
curl.exe -s -H "Authorization: Bearer <ADMIN_API_KEY>" http://localhost:8000/metrics | Select-String '^webhook_'
(Invoke-WebRequest http://127.0.0.1:9100/metrics -UseBasicParsing).Content -split "`n" | Select-String '^webhook_'
```

Details: [docs/observability.md](docs/observability.md) and
[reading the logs](docs/dev-environment.md#reading-the-logs).

## Troubleshooting

**Port 5432 is not available.** A PostgreSQL installed on the host is probably using it. Set
`DB_HOST_PORT=5433` in `.env`. The containers still talk to each other on 5432.

**Database `webhook_observatory_test` does not exist.** The init script runs only on an empty
data volume. Create the database by hand, or wipe the volume (this deletes all data):

```powershell
docker compose exec db createdb -U postgres webhook_observatory_test
# or: docker compose down -v
```

## Documentation

| Where | What |
|---|---|
| [docs/deployment.md](docs/deployment.md) | Deploying the public demo (`DEMO_MODE`), and what to check before sharing it |
| [docs/](docs/README.md) | Why and how: product, domain, architecture, data model, API, reliability, security, observability, testing |
| [docs/decisions/](docs/decisions/README.md) | Architecture decision records |
| `openspec/specs/` | What the system does today: requirements and scenarios, the source of truth for behavior |
| `openspec/changes/` | Work in progress; `archive/` holds every past change |
| [docs/roadmap.md](docs/roadmap.md) | How the project was built, change by change, and possible future changes |

## Non-goals

Deliberately left out to keep the system small: exactly-once delivery (impossible in general, so
the system offers at-least-once delivery with idempotency keys), multi-tenancy and user accounts,
high availability, rate limiting outside the public demo, and provider-specific signature formats. Redis Streams,
OpenTelemetry and rate limiting are listed as possible future changes in the
[roadmap](docs/roadmap.md#possible-future-changes-learning).
