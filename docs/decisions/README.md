# Architecture decision records

One short file per important decision: the context, the options considered, the decision and its
consequences. For what the system does today, see `openspec/specs/`; for the big picture, see
[../architecture.md](../architecture.md).

| ADR | Title | Summary |
|---|---|---|
| [0001](0001-postgres-as-job-queue.md) | PostgreSQL as source of truth and job queue | The `deliveries` table is the queue (`SKIP LOCKED` plus a lease); no Redis, outbox or broker |
| [0002](0002-at-least-once-delivery.md) | At-least-once delivery with idempotency keys | Retry on ambiguous failures and send a stable `Idempotency-Key`; destinations deduplicate |
| [0003](0003-single-admin-api-key.md) | Single admin API key, no workspaces | One `ADMIN_API_KEY` guards the admin API; no users, no tenants |
| [0004](0004-store-raw-body.md) | Store the raw request body as bytes | `bytea` body kept exactly as received, for faithful inspection, HMAC and replay |
| [0005](0005-encrypt-stored-secrets.md) | Encrypt stored secrets with Fernet | HMAC secrets and destination auth values are encrypted at rest and write-only in the API |
| [0006](0006-outbound-url-safety.md) | Outbound URL safety (SSRF mitigation) | Validate URL and resolved IPs before every attempt; no redirects, bounded timeouts |
| [0007](0007-keyset-cursor-pagination.md) | Keyset cursor pagination for list endpoints | Order by `(created_at, id)` with an opaque cursor; no offsets and no total count |
| [0008](0008-delivery-claim-and-lease.md) | Delivery claim, lease and fencing | Two short transactions around the HTTP call; the lease and `attempt_count` fence stale workers |
| [0009](0009-retry-scheduling-and-lease-recovery.md) | Retry scheduling and expired-lease recovery | Pure retry policy with backoff, jitter and `Retry-After`; abandoned attempts count and end in dead letter |
| [0010](0010-hmac-signature-verification.md) | HMAC signature verification at ingest | Generic `hmac-sha256` over the raw body, checked in the storing transaction; one `401` for every failure |
| [0011](0011-ingest-deduplication.md) | Ingest deduplication by provider event id | Partial unique index and `ON CONFLICT DO NOTHING`; a duplicate answers `200` |
| [0012](0012-structured-logging.md) | Structured logging and request correlation | stdlib JSON lines with a fixed set of members and `X-Request-ID` correlation |
| [0013](0013-metrics.md) | Metrics | `prometheus-client`, one scrape target per process, closed label sets, nothing sensitive |
| [0014](0014-retention.md) | Retention sweep in the worker | A worker task deletes events older than `RETENTION_DAYS` in short batches, keeping unfinished work |
| [0015](0015-read-only-api-key.md) | Optional read-only API key | `READONLY_API_KEY` may only `GET`; for instances whose data is public |
| [0016](0016-demo-mode.md) | Demo mode | Server-written scenarios, self-hosted receivers, seeded history, demo-only limits and one-container launcher |

## How to add one

1. Copy [0000-template.md](0000-template.md) to `NNNN-short-title.md`, using the next number.
2. Fill it in, keeping it short.
3. Add a row to the table above, and link it from the doc it affects.
