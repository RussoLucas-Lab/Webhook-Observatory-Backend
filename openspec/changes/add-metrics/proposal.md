## Why

The JSON logs from `add-structured-logging` answer "what happened to this webhook?". They do not
answer "how is the system doing right now?": how many webhooks per minute arrive, how many are
rejected, how slow ingest and destinations are, whether the queue is growing, and how many
deliveries sit in dead-letter. To answer those from logs you have to count lines. Metrics are the
next step in Phase 3 of `docs/roadmap.md`, and the metric set is already sketched in
`docs/observability.md`.

The name and scope come from `docs/roadmap.md`: "`/metrics` with the metric set in
observability.md". Two deviations are called out instead of being decided silently:

- The doc's `result` label (`accepted`, `duplicate`, `rejected`) is split into the outcomes the
  ingest route already logs (`not_found`, `too_large`, `signature_rejected`, `error`), so a burst of
  bad signatures can be told apart from a scanner probing tokens (Open Question 4).
- The doc leaves open how the worker exposes its metrics, because the worker is not an HTTP server.
  This change gives it a small metrics port (Open Question 3).

## What Changes

- **`GET /metrics` on the API** in the Prometheus text format. It requires the admin API key
  (`Authorization: Bearer …`), as every Prometheus server can send it. It sits at the root,
  outside `/api/v1`, because `/metrics` is the path Prometheus uses by default.
- **Ingest metrics, written by the API**:
  - `webhook_events_received_total{result}`, a counter. `result` is one of `accepted`,
    `duplicate`, `not_found`, `too_large`, `signature_rejected` or `error`. Each request handled
    by the ingest route counts exactly once, with the same outcome as its log record.
  - `webhook_ingest_duration_seconds`, a histogram of how long the ingest route took, with no labels.
- **Queue gauges, computed by the API from the database on each scrape**:
  - `webhook_deliveries_due`: deliveries the worker would claim right now. That means `pending`
    or `retry_scheduled`, due, and sent to an `active` destination (the same rule as the claim).
  - `webhook_deliveries_dead_letter`: deliveries in `dead_letter`.

  The API computes them, not the worker. So when the worker is down, `due` keeps growing on a
  target that is still up, which is exactly the signal you want.
- **Delivery metrics, written by the worker**, on its own metrics port `WORKER_METRICS_PORT`
  (default `9100`, `0` turns it off). There is no authentication. Compose publishes the port on
  `127.0.0.1` only:
  - `webhook_delivery_attempts_total{outcome}`, a counter. `outcome` is one of `success`,
    `retryable_error`, `permanent_error` or `abandoned`. These are the outcomes the attempt history
    records, counted when the worker commits them.
  - `webhook_delivery_duration_seconds`, a histogram of how long the destination took. It covers
    attempts that sent a request and has no labels.
- **Labels are a closed set.** No id, URL, host, header, token or payload value is ever a label or
  a label value. Each metric's labels can only take the values listed above.
- **When the database fails, the scrape still works.** If the gauge query fails or exceeds
  `HEALTH_DB_TIMEOUT_SECONDS`, `/metrics` still answers `200` with the counters and histograms,
  leaves the two gauges out and logs `metrics.database_unavailable`.
- **If the metrics port fails, deliveries don't stop.** When the worker cannot open its metrics
  port, it logs `worker.metrics_unavailable` and keeps delivering.
- **New dependency** `prometheus-client`. **New setting** `WORKER_METRICS_PORT`. No migration, no
  new service, and no change to any existing route, status code or body.

Seven decisions with real trade-offs are listed as Open Questions in `design.md`, each with options
and a recommendation. The specs and tasks assume the recommended options. Nothing gets implemented
until the developer confirms them.

Non-goals (explicitly out of scope):

- Running Prometheus or Grafana: no new container and no dashboards. For the demo, `/metrics` is
  read with `curl`. A Compose profile with Prometheus and Grafana is a possible future change.
- Traces and OpenTelemetry (`add-opentelemetry`).
- Generic HTTP metrics for every route (request count and latency by route and status), and
  metrics for the admin API.
- Multi-process aggregation: Uvicorn runs one process and the worker is one container. Scaling
  either one gives one target per process (see design, Risks).
- Per-endpoint, per-destination or per-project metrics (high cardinality). The admin API and the
  logs answer those questions.
- Alerting rules.
- Leaving `/metrics` scrapes out of the access log. Every scrape writes one access record. That is
  a possible future change if it gets noisy.
- A worker heartbeat or a liveness metric for the worker. A stopped worker shows up as a scrape
  target that is down, and as `webhook_deliveries_due` growing.

## Capabilities

### New Capabilities
- `metrics`: the metrics contract of both processes. It covers the `/metrics` endpoint of the API
  and its authentication, the worker's metrics port, the metric names, types and label values,
  what increments each metric and when, how the gauges are computed, behavior when the database is
  unavailable, and the rule that no sensitive or high-cardinality value becomes a label.

### Modified Capabilities
- `admin-auth`: "Admin API routes require the admin API key" says every route outside `/api/v1`
  is public. It now also lists `GET /metrics` as protected, and the "every admin route is
  protected" scenario covers it. The uniform `401` applies unchanged.
- `app-configuration`: new requirement for `WORKER_METRICS_PORT`: an integer, `0` or between `1024`
  and `65535`, default `9100`, and invalid values refuse startup with an error naming the setting.
  `.env.example` lists it.

No requirement changes in `event-capture` (its outcome-record table stays as it is, and the metric
mirrors it from the `metrics` spec), `delivery-dispatch`, `worker-process` (start, idle and shutdown
behavior are unchanged; the metrics port is specified in `metrics`), `structured-logging` (the two
new events use the existing members `error_type` and `reason`, so the fixed field set does not
change) or `service-health`.

## Impact

- Code:
  - a new feature package `app/metrics/`: `definitions.py` holds the metric objects (module level,
    default registry), the histogram buckets and the label values as constants; `service.py` holds
    the gauge query and the rendering; `router.py` holds `GET /metrics`;
  - `app/main.py` mounts the metrics router;
  - `app/events/ingest.py` records the outcome and duration once per request, next to the
    existing outcome logs;
  - `app/worker/__main__.py` starts the metrics server and counts the outcome and duration after
    `finish` commits;
  - `app/worker/claim.py` or the worker loop counts `abandoned` for each recovered lease;
  - `app/config.py` and `.env.example` get `WORKER_METRICS_PORT`.
- Database: no migration. Each scrape runs one read-only query with two counts (see design).
  `dead_letter` has no index, so its count is a sequential scan. That is fine at lab scale and is
  noted as a risk.
- API: one new route, `GET /metrics` (`text/plain; version=0.0.4`), documented in OpenAPI under the
  `metrics` tag with the admin security scheme. No existing route changes.
- Infra: `uv add prometheus-client` (`uv.lock` changes, rebuild the image). `compose.yaml`
  publishes the worker's `127.0.0.1:9100:9100`. No new container.
- Tests: unit tests for label values and buckets; integration tests for each ingest result,
  attempt outcome and gauge, for auth on `/metrics`, the database-down scrape, the worker metrics
  server (port `0` disables it, a busy port does not stop delivery) and a sweep showing that no
  token, URL or payload marker appears in either metrics output.
- Docs: `docs/roadmap.md` (🟨 now, ✅ on archive); `docs/observability.md` (§ Metrics rewritten
  with the final set, both targets and an example scrape; two new log events in the catalogue);
  `docs/api.md` (`/metrics`); `docs/security.md` (metrics exposure, label rule, why the worker port
  is unauthenticated); `docs/architecture.md` (the worker's metrics port); `docs/dev-environment.md`
  (how to read the metrics with `curl`/PowerShell). ADR-0001 to ADR-0012 stay as they are. **One new
  ADR**: `docs/decisions/0013-metrics.md` (library, one target per process, gauges computed from
  the database by the API, auth on the API target versus network-only on the worker target).
- Conflicts found between docs, specs and code:
  - The doc's `result` values (`accepted`, `duplicate`, `rejected`) are finer here; see Why.
  - The doc does not say what `outcome` means. Here it is the attempt history's outcome (including
    `abandoned`), not the delivery status.
  - The `admin-auth` spec says every route outside `/api/v1` needs no key. The `/metrics` route
    changes that, so the requirement is modified instead of being contradicted.
