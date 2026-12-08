# Observability

Start small: good logs first, metrics next, traces as a future learning change.

## Structured logs (first)

- JSON lines to stdout (Docker collects them). Library: stdlib `logging` with a JSON formatter
  (or `structlog` if it stays simple).
- Every API request gets a `request_id` (from `X-Request-ID` if present, else generated) returned in the
  response header and bound to all log lines of that request.
- The worker binds `delivery_id`, `event_id`, `attempt_number` while processing.

Fields:

| Field | Example |
|---|---|
| `timestamp` | `2026-01-15T12:30:00.123Z` |
| `level` | `INFO` |
| `service` | `api` / `worker` |
| `message` | `delivery.attempt.finished` |
| `request_id`, `endpoint_id`, `event_id`, `delivery_id`, `attempt_number` | when available |
| `status`, `http_status`, `duration_ms`, `error_code` | when relevant |

Useful log events: `ingest.accepted`, `ingest.rejected` (reason), `ingest.signature_rejected`
(reason), `ingest.signature_secret_unreadable`, `ingest.duplicate`,
`ingest.event_id_unusable` (reason), `delivery.claimed`,
`delivery.attempt.finished`, `delivery.dead_lettered`, `delivery.retry_scheduled`, `delivery.lease_expired`, `delivery.lease_lost`, `worker.started`, `worker.stopping`.

Never log payloads or secrets (see security.md).

## Metrics (later change)

Expose `/metrics` (Prometheus format) via `prometheus-client`, protected by the admin key or only on the
internal network.

| Metric | Type | Labels |
|---|---|---|
| `webhook_events_received_total` | counter | `result` (accepted, duplicate, rejected) |
| `webhook_ingest_duration_seconds` | histogram | — |
| `webhook_delivery_attempts_total` | counter | `outcome` |
| `webhook_delivery_duration_seconds` | histogram | — |
| `webhook_deliveries_due` | gauge | — (queried periodically) |
| `webhook_deliveries_dead_letter` | gauge | — |

Never use ids, URLs or payload data as labels (high cardinality, data exposure).

The worker is not an HTTP server; it can expose metrics on a small port with
`prometheus_client.start_http_server`, or the gauges can be computed by the API from the DB.

## Traces (future)

OpenTelemetry with trace context stored on the delivery so a trace can link ingest → worker attempt.
Only after logs and metrics are useful.

## Health

- `GET /health` → `200 {"status": "ok"}` if the process is up and a `SELECT 1` succeeds.
- If the database cannot be reached, or does not answer within `HEALTH_DB_TIMEOUT_SECONDS`
  (default 2), it returns `503` `application/problem+json` with no connection details.
- Worker: logs a heartbeat every N polls; Docker restart policy `unless-stopped`.
