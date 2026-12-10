# Observability

Structured logs and metrics are implemented; traces are a possible future learning change.

## Structured logs

Implemented (ADR-0012). Both processes write **one JSON object per line to stdout**; Docker collects
it. Library: stdlib `logging` with our own formatter (`app/logging_config.py`) and `contextvars`
(`app/log_context.py`). The threshold is `LOG_LEVEL`. Uvicorn's records (start-up, errors, access)
use the same format.

```json
{"timestamp": "2026-01-15T12:30:00.123Z", "level": "INFO", "service": "worker", "logger": "app.worker",
 "message": "delivery.succeeded", "event_id": "…", "delivery_id": "…", "attempt_number": 1,
 "http_status": 200, "duration_ms": 41}
```

### Fields

Only these are ever written. A value attached to a record under another name is dropped; a member
without a value is omitted. A new member goes into `app/logging_config.py` and into this table.

| Group | Members |
|---|---|
| Base (every record) | `timestamp` (UTC, milliseconds, `Z`), `level`, `service` (`api` / `worker`), `logger`, `message` |
| Context | `request_id`, `endpoint_id`, `event_id`, `delivery_id`, `attempt_number` |
| Detail | `destination_id`, `status`, `http_status`, `duration_ms`, `error_code`, `reason`, `error_type`, `delay_seconds`, `method`, `route`, `poll_interval_seconds`, `batch_size`, `deleted_count` |
| Failure | `exception` (type, message and stack trace as one string) |

For the application's own records `message` is an event name. For third-party records it is their
formatted text.

### Events

Every record of an API request also has `request_id`. "Delivery context" is `delivery_id`,
`event_id` and `attempt_number`.

| `message` | Level | Members |
|---|---|---|
| `ingest.accepted` | INFO | `endpoint_id`, `event_id` |
| `ingest.rejected` | INFO | `reason` (`not_found`, `too_large`); `endpoint_id` only for `too_large` |
| `ingest.signature_rejected` | INFO | `endpoint_id`, `reason` (`missing`, `repeated`, `mismatch`) |
| `ingest.signature_secret_unreadable` | ERROR | `endpoint_id` |
| `ingest.duplicate` | INFO | `endpoint_id`, `event_id` (the stored event) |
| `ingest.event_id_unusable` | INFO | `endpoint_id`, `reason` (`repeated`, `too_long`) |
| `delivery.replay_created` | INFO | `delivery_id`, `event_id`, `destination_id` |
| `destination.url_rejected` | INFO | `reason` |
| `health.database_unavailable` | WARNING | `error_type` |
| `metrics.database_unavailable` | WARNING | `error_type` |
| `request.unhandled_error` | ERROR | `method`, `route` (template, never the path), `exception` |
| `worker.started` | INFO | `poll_interval_seconds`, `batch_size` |
| `worker.stopping` | INFO | — |
| `worker.claim_failed` | WARNING | — |
| `worker.metrics_unavailable` | WARNING | `error_type` |
| `retention.completed` | INFO | `deleted_count`, `duration_ms`; every sweep, `0` included |
| `retention.failed` | WARNING | `error_type`, `deleted_count` (committed before the failure) |
| `retention.disabled` | INFO | — |
| `delivery.claimed` | INFO | delivery context |
| `delivery.succeeded` | INFO | delivery context, `http_status`, `duration_ms` |
| `delivery.retry_scheduled` | INFO | delivery context, `error_code`, `delay_seconds`, `http_status` if answered |
| `delivery.dead_lettered` | INFO | delivery context, `reason`, `error_code`, `http_status` if answered |
| `delivery.lease_lost` | WARNING | delivery context |
| `delivery.send_failed` | ERROR | delivery context, `error_type` |
| `worker.finish_failed` | WARNING | delivery context |
| `delivery.lease_expired` | WARNING | `delivery_id`, `event_id`, `attempt_number` of the abandoned attempt, `status` |

An ingest request handled by the route writes exactly one of the first five (or
`request.unhandled_error`). A claimed attempt writes `delivery.claimed` and at most one of
`succeeded`, `retry_scheduled`, `dead_lettered`, `lease_lost`, `finish_failed`. Outcome records are
written after the commit.

Never log payloads or secrets (see security.md).

### Following one webhook

1. Within the API, by `request_id`: every response has it in `X-Request-ID`, and every record
   written while the request was handled carries it (the caller may choose it, see api.md).
2. Across processes, by `event_id`: `ingest.accepted` has `request_id` + `event_id`; every worker
   record of its deliveries has `event_id` + `delivery_id`. The request id is not stored, so worker
   records never have it.

How to filter in PowerShell: [dev-environment.md](dev-environment.md#reading-the-logs).

### Known limits

- Plain text, not JSON: the error printed when settings cannot be loaded, the lines of Uvicorn's
  `--reload` supervisor (local Compose only) and the Alembic command line.
- The access record of an unhandled `500` has no `request_id`; the `request.unhandled_error` record
  and the response header do. That response also has no CORS headers.
- An unhandled error is written twice: ours and Uvicorn's `Exception in ASGI application`.
- Possible future changes: `LOG_FORMAT=text` for local development, our own access record with
  route and duration, CORS headers on the unhandled `500`, a non-blocking `QueueHandler`, a worker
  heartbeat.

## Metrics

Prometheus text format, from `prometheus-client` (ADR-0013). Two scrape targets, one per process.

| Metric | Type | Labels and values | Process | What increments it |
|---|---|---|---|---|
| `webhook_events_received_total` | counter | `result`: `accepted`, `duplicate`, `not_found`, `too_large`, `signature_rejected`, `error` | API | Each request handled by the ingest route, once, with the result of its response. A `405` is not counted |
| `webhook_ingest_duration_seconds` | histogram | — | API | The same requests: seconds from the start of the route to the decision (reading the body included) |
| `webhook_delivery_attempts_total` | counter | `outcome`: `success`, `retryable_error`, `permanent_error`, `abandoned` | worker | A result the worker committed (and still owned), or a lease it recovered (`abandoned`) |
| `webhook_delivery_duration_seconds` | histogram | — | worker | Attempts that sent a request: the recorded duration. Not rejected URLs, nor `abandoned` |
| `webhook_events_deleted_total` | counter | — | worker | Events deleted by each committed retention batch (not their deliveries or attempts) |
| `webhook_deliveries_due` | gauge | — | API | Computed at each scrape: deliveries a worker would claim now (active destination) |
| `webhook_deliveries_dead_letter` | gauge | — | API | Computed at each scrape: deliveries in `dead_letter` |

All label series exist from process start with the value `0`. Both processes also export the
standard `process_*` and `python_*` metrics. Never use ids, URLs or payload data as labels (high
cardinality, data exposure): `result` and `outcome` come from two tuples in
`app/metrics/definitions.py`, and a test checks every sample.

### Targets

| Target | Where | Protection |
|---|---|---|
| API | `GET /metrics` on the API port | `Authorization: Bearer <ADMIN_API_KEY>`, like `/api/v1` |
| Worker | `WORKER_METRICS_PORT` (default `9100`, `0` disables), any path | none; published by Compose on `127.0.0.1` only |

Select by `job` in dashboards: each process shows the other's families at `0`.

If the database fails or does not answer within `HEALTH_DB_TIMEOUT_SECONDS`, the API's `/metrics`
still answers `200` with the counters and histograms, leaves the two gauges out (an alert on
`absent(webhook_deliveries_due)` catches it) and logs `metrics.database_unavailable`. If the worker
cannot open its port it logs `worker.metrics_unavailable` and keeps delivering.

Example Prometheus configuration:

```yaml
scrape_configs:
  - job_name: webhook-observatory-api
    metrics_path: /metrics
    authorization:
      type: Bearer
      credentials_file: /etc/prometheus/admin-api-key   # a file holding ADMIN_API_KEY
    static_configs:
      - targets: ["api:8000"]
  - job_name: webhook-observatory-worker
    static_configs:
      - targets: ["worker:9100"]
```

### Known limits

- Counters reset when a process restarts: use `rate()` / `increase()`.
- One target per process. Several Uvicorn workers or several worker replicas each have their own
  counters (Prometheus sums replicas; multiple Uvicorn workers would need multiprocess mode).
- `abandoned` is counted when another poll recovers the lease, up to `LEASE_SECONDS` late.
- Each scrape of the API writes one access record.
- `dead_letter` is a sequential scan (fine at this scale).

## Traces (future)

OpenTelemetry with trace context stored on the delivery so a trace can link ingest → worker attempt.
Only after logs and metrics are useful.

## Health

- `GET /health` → `200 {"status": "ok"}` if the process is up and a `SELECT 1` succeeds.
- If the database cannot be reached, or does not answer within `HEALTH_DB_TIMEOUT_SECONDS`
  (default 2), it returns `503` `application/problem+json` with no connection details.
- Worker: Docker restart policy `unless-stopped`. There is no heartbeat record (possible future
  change).
