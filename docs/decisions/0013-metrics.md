# ADR-0013: Metrics

- **Status:** accepted
- **Date:** 2026-12-09
- **Related change:** `openspec/changes/archive/2026-12-09-add-metrics`

## Context

Logs say what happened to one webhook. Nothing said how the system behaves as a whole: how many
requests are rejected, how long destinations take, whether the queue is growing. Two processes hold
those facts (the API knows about ingest, the worker about attempts), and the queue size lives in
the database. The answer must not add a service (no Prometheus, Pushgateway or Redis container) and
must not weaken the rule that secrets and payloads never leave the process.

## Options considered

- **Library:** `prometheus-client` (chosen), the text format written by hand, or `aioprometheus`.
- **Protecting the API target:** the admin key (chosen), a dedicated `METRICS_TOKEN`, or no
  protection.
- **Worker metrics:** a metrics port on the worker (chosen), counts derived from `delivery_attempts`
  by the API, or counters written by the worker to a table.
- **Queue gauges:** computed by the API at scrape time (chosen), computed by the worker on a timer,
  or both.

## Decision

- `prometheus-client`, with the metric objects at module level on the default registry
  (`app/metrics/definitions.py`). Six metrics at first: `webhook_events_received_total{result}`,
  `webhook_ingest_duration_seconds`, `webhook_delivery_attempts_total{outcome}`,
  `webhook_delivery_duration_seconds`, `webhook_deliveries_due`, `webhook_deliveries_dead_letter`.
  `add-retention` later added a seventh, the worker's `webhook_events_deleted_total` (events
  removed by each committed sweep batch).
- **One scrape target per process.** The API serves `GET /metrics` behind the admin key (the same
  `401` as the admin API). The worker serves its own registry on `WORKER_METRICS_PORT` (default
  `9100`, `0` disables it), with no authentication, published on `127.0.0.1` only by Compose. A busy
  port logs `worker.metrics_unavailable` and the worker keeps delivering.
- **Each fact is counted once, in the process that knows it, where its log record is written.**
  Ingest results at the point where the response is decided; attempts only when the worker commits
  the result (`owned`), and `abandoned` by whoever recovers the lease. A counter then agrees with
  `delivery_attempts` over the same period.
- **The gauges are computed by the API** from one read-only query per scrape, with the same
  "due" rule as the claim query. If the database fails or is slow, `/metrics` still answers `200`
  and leaves both gauges out, instead of serving a stale value or `0`.
- **Labels are a closed set**: `result` and `outcome`, with values from two tuples in the code. No
  id, token, URL, host, header or part of a body is ever a label or a value.
- The content type is `CONTENT_TYPE_PLAIN_0_0_4`: `generate_latest` writes format 0.0.4, while
  `CONTENT_TYPE_LATEST` announces 1.0.0 in recent versions of the library.

## Consequences

- ➕ No new infrastructure, and a scrape needs nothing from the worker to work.
- ➕ "Due keeps growing" stays visible when the worker is dead, because the API computes it.
- ➕ A metrics sweep test (markers in every input) guards the "nothing sensitive" rule.
- ➖ Counters reset when a process restarts (normal for Prometheus: `rate()` handles it) and each
  process has its own: `--workers N` for Uvicorn would need multiprocess mode.
- ➖ Both processes export every family (the other's at `0`).
- ➖ The admin key also lives in Prometheus's configuration. A dedicated `METRICS_TOKEN` would limit
  that, at the cost of a second secret.
- ➖ The worker port has no authentication: anyone on the Docker network can read counts.
- ➖ `abandoned` is counted one lease period late, when another poll recovers the attempt.
- ➖ `dead_letter` is counted with a sequential scan. A partial index is a possible future change.
- Revisit with `add-opentelemetry` or if Prometheus is ever added to Compose.
