# metrics Specification

## Purpose
The Prometheus metrics of the system: the API's protected `/metrics` endpoint (ingest counters, ingest duration, queue gauges computed from the database), the worker's own metrics port (delivery attempts and destination response time), and the rule that labels are a closed set and never carry identifiers, URLs or payload data.
## Requirements
### Requirement: The API exposes metrics in the Prometheus text format
The API SHALL serve `GET /metrics`. On success it SHALL answer `200` with content type
`text/plain` with a `version` parameter (the Prometheus text exposition format). The body SHALL
contain at least the metric families `webhook_events_received_total`,
`webhook_ingest_duration_seconds`, `webhook_deliveries_due` and `webhook_deliveries_dead_letter`.
`/metrics` MUST require the admin API key exactly as the routes under `/api/v1` do (see the
`admin-auth` capability). A missing or invalid key MUST get the same `401`
`application/problem+json` response as the admin API. The route SHALL appear in the OpenAPI
document with the admin security scheme.

#### Scenario: Metrics with a valid key
- **GIVEN** the API runs with a configured `ADMIN_API_KEY`
- **WHEN** a client sends `GET /metrics` with `Authorization: Bearer <ADMIN_API_KEY>`
- **THEN** the response status is `200`
- **AND** the content type starts with `text/plain; version=`
- **AND** the body has `# TYPE webhook_events_received_total counter`, `# TYPE webhook_ingest_duration_seconds histogram`, `# TYPE webhook_deliveries_due gauge` and `# TYPE webhook_deliveries_dead_letter gauge`

#### Scenario: Metrics without a key
- **WHEN** a client sends `GET /metrics` without an `Authorization` header
- **THEN** the response status is `401` with content type `application/problem+json`
- **AND** the body has no metric family

#### Scenario: Metrics in the OpenAPI document
- **WHEN** a client fetches `/openapi.json`
- **THEN** it has the path `/metrics` with operation `get`, which requires the admin security scheme

### Requirement: Every ingest request is counted once with its result
The API SHALL keep the counter `webhook_events_received_total` with one label `result`. Each
request handled by the ingest route (`POST /ingest/{token}` and anything below an ingest URL)
MUST increase exactly one series by exactly `1`. The label value is decided by the response, the
same way the outcome log record is (see the `event-capture` capability):

| Response | `result` |
|---|---|
| `202` accepted | `accepted` |
| `200` duplicate | `duplicate` |
| `404` unknown, disabled or revoked token, or a path below an ingest URL | `not_found` |
| `413` body over the limit | `too_large` |
| `401` signature missing, repeated or wrong | `signature_rejected` |
| `500` (stored signature secret unreadable, or any unexpected failure in the route) | `error` |

A request that the router answers before it reaches the route (`405` for a method other than
`POST`) MUST NOT be counted. `accepted` MUST be counted only after the event is durably stored.
All six series MUST be present from process start with the value `0`, so that a rate can be
computed before the first request of each kind.

#### Scenario: Accepted request is counted
- **GIVEN** an active endpoint with token `T` and the value `A` of `webhook_events_received_total{result="accepted"}`
- **WHEN** a sender sends `POST /ingest/T` and gets `202`
- **THEN** `webhook_events_received_total{result="accepted"}` is `A + 1`
- **AND** no other series of `webhook_events_received_total` changed

#### Scenario: Duplicate is counted as duplicate, not as accepted
- **GIVEN** an endpoint with `event_id_header` `X-Event-Id` that already stored an event with id `evt_1`
- **WHEN** a sender sends it again with `X-Event-Id: evt_1` and gets `200`
- **THEN** `result="duplicate"` increased by `1` and `result="accepted"` did not change

#### Scenario: Rejections are counted by reason
- **WHEN** a sender sends `POST /ingest/unknown-token-xyz` (`404`), a body over `MAX_INGEST_BODY_BYTES` to an active endpoint (`413`), and a wrong signature to an endpoint that requires one (`401`)
- **THEN** `result="not_found"`, `result="too_large"` and `result="signature_rejected"` each increased by `1`

#### Scenario: Path below an ingest URL is counted as not found
- **WHEN** a sender sends `POST /ingest/T/extra`
- **THEN** the response is `404` and `result="not_found"` increased by `1`

#### Scenario: Unreadable signature secret is counted as error
- **GIVEN** an endpoint whose stored signature secret cannot be decrypted
- **WHEN** a sender sends a request to it and gets `500`
- **THEN** `result="error"` increased by `1`

#### Scenario: Wrong method is not counted
- **WHEN** a sender sends `GET /ingest/T` and gets `405`
- **THEN** no series of `webhook_events_received_total` changed

#### Scenario: Series exist before any request
- **GIVEN** a freshly started API that has received no ingest request
- **WHEN** a client scrapes `/metrics`
- **THEN** the body has a sample for each of the six `result` values

### Requirement: Ingest duration is observed
The API SHALL keep the histogram `webhook_ingest_duration_seconds` with no labels. Each request
counted in `webhook_events_received_total` MUST add exactly one observation: the seconds from the
moment the route starts handling the request until its response is decided. That time includes
reading the body. The buckets MUST be `0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10`
(plus `+Inf`).

#### Scenario: One observation per counted request
- **GIVEN** the value `C` of `webhook_ingest_duration_seconds_count`
- **WHEN** a sender sends one accepted request and one request with an unknown token
- **THEN** `webhook_ingest_duration_seconds_count` is `C + 2`

#### Scenario: Wrong method adds no observation
- **WHEN** a sender sends `GET /ingest/T` and gets `405`
- **THEN** `webhook_ingest_duration_seconds_count` did not change

### Requirement: Queue gauges are computed from the database on each scrape
On each successful scrape of `/metrics`, the API SHALL query the database and report two gauges
with no labels:

- `webhook_deliveries_due`: the number of deliveries the worker would claim at that moment. These
  are deliveries with status `pending` or `retry_scheduled`, `next_attempt_at` not in the future,
  and a destination whose status is `active`.
- `webhook_deliveries_dead_letter`: the number of deliveries with status `dead_letter`.

The values MUST reflect the database at the time of the scrape, not at an earlier one. The query
MUST NOT lock or change any row.

#### Scenario: Due deliveries are counted
- **GIVEN** three deliveries `pending` and due to an `active` destination, one `retry_scheduled` with `next_attempt_at` one hour in the future, and one `pending` and due to a `disabled` destination
- **WHEN** a client scrapes `/metrics`
- **THEN** `webhook_deliveries_due` is `3`

#### Scenario: Dead-lettered deliveries are counted
- **GIVEN** two deliveries in `dead_letter` and one `succeeded`
- **WHEN** a client scrapes `/metrics`
- **THEN** `webhook_deliveries_dead_letter` is `2`

#### Scenario: Gauges follow the database
- **GIVEN** a scrape reported `webhook_deliveries_dead_letter` `2`
- **WHEN** one of those deliveries is replayed and the client scrapes again
- **THEN** the second scrape reports the dead-letter count as it is in the database now

#### Scenario: Scrape does not block the worker
- **GIVEN** a due delivery
- **WHEN** a scrape and a worker claim run at the same time
- **THEN** the worker claims the delivery without waiting for the scrape

### Requirement: A database failure does not fail the scrape
When the gauge query fails, or does not finish within `HEALTH_DB_TIMEOUT_SECONDS`, `/metrics` SHALL
still answer `200` with every counter and histogram. It MUST leave out both gauge families instead
of reporting a stale or zero value. The API SHALL log one `metrics.database_unavailable` record at
`WARNING` with `error_type` (the exception's class name only) and no connection details.

#### Scenario: Database unreachable during a scrape
- **GIVEN** the database is unreachable
- **WHEN** a client scrapes `/metrics` with the admin key
- **THEN** the response status is `200`
- **AND** the body has `webhook_events_received_total` and no sample of `webhook_deliveries_due` or `webhook_deliveries_dead_letter`
- **AND** one record has `message` `metrics.database_unavailable`, `level` `WARNING` and an `error_type`
- **AND** neither the body nor the record contains the database host, user or password

#### Scenario: Slow database
- **GIVEN** `HEALTH_DB_TIMEOUT_SECONDS` is `1` and the gauge query takes longer
- **WHEN** a client scrapes `/metrics`
- **THEN** the response arrives in about one second with status `200` and without the two gauges

### Requirement: The worker exposes its own metrics
When `WORKER_METRICS_PORT` is not `0`, the worker SHALL serve the Prometheus text format over HTTP
on that port, on every interface of its container, for as long as it runs. The endpoint MUST NOT
require authentication. It MUST be reachable from the host only on `127.0.0.1` in the local
Compose stack. Its body SHALL contain at least `webhook_delivery_attempts_total` and
`webhook_delivery_duration_seconds`. When `WORKER_METRICS_PORT` is `0`, the worker MUST NOT open
any port. When the port cannot be opened (for example, it is already in use), the worker SHALL log
one `worker.metrics_unavailable` record at `WARNING` with `error_type` and keep claiming and
delivering as without metrics.

#### Scenario: Worker metrics are served
- **GIVEN** the worker runs with `WORKER_METRICS_PORT=9100`
- **WHEN** a client sends `GET /metrics` to port `9100` of the worker
- **THEN** the response status is `200` with content type starting with `text/plain; version=`
- **AND** the body has `# TYPE webhook_delivery_attempts_total counter` and `# TYPE webhook_delivery_duration_seconds histogram`

#### Scenario: Worker metrics disabled
- **GIVEN** `WORKER_METRICS_PORT=0`
- **WHEN** the worker starts and delivers a due delivery
- **THEN** the delivery is `succeeded` and the worker listens on no port

#### Scenario: Port already in use
- **GIVEN** another process already listens on the configured `WORKER_METRICS_PORT`
- **WHEN** the worker starts
- **THEN** one record has `message` `worker.metrics_unavailable` and `level` `WARNING`
- **AND** the worker still delivers a due delivery to `succeeded`

#### Scenario: Published only on the loopback interface
- **WHEN** the developer reads `compose.yaml`
- **THEN** the worker's metrics port is published as `127.0.0.1:9100:9100`, and the API's port mapping is unchanged

### Requirement: Every recorded attempt is counted with its outcome
The worker SHALL keep the counter `webhook_delivery_attempts_total` with one label `outcome`, whose
values are the attempt-history outcomes `success`, `retryable_error`, `permanent_error` and
`abandoned`. It MUST increase `outcome` by `1` when, and only when, the worker commits that
outcome for an attempt:

- after it records the result of its own attempt (`success`, `retryable_error` or
  `permanent_error`). An attempt whose lease was lost, whose result could not be written, or
  whose send failed unexpectedly MUST NOT be counted by that worker;
- for each expired lease it recovers (`abandoned`), whichever worker made the attempt.

All four series MUST be present from process start with the value `0`.

#### Scenario: Successful attempt
- **GIVEN** a due delivery to a destination that answers `200`
- **WHEN** the worker processes it
- **THEN** `webhook_delivery_attempts_total{outcome="success"}` increased by `1` and no other series changed

#### Scenario: Retryable and permanent failures
- **GIVEN** one due delivery to a destination that answers `503` and one to a destination that answers `400`
- **WHEN** the worker processes them
- **THEN** `outcome="retryable_error"` and `outcome="permanent_error"` each increased by `1`

#### Scenario: Attempt that cannot reach the destination
- **GIVEN** a due delivery to a destination that times out
- **WHEN** the worker processes it
- **THEN** `outcome="retryable_error"` increased by `1`

#### Scenario: Recovered lease
- **GIVEN** a delivery in `processing` whose lease has expired
- **WHEN** a worker claims a batch
- **THEN** `outcome="abandoned"` increased by `1`

#### Scenario: Lost lease is not counted
- **GIVEN** a worker whose lease on a delivery expired and was recovered by another worker before it reported its result
- **WHEN** the first worker tries to record the result
- **THEN** that worker's `success`, `retryable_error` and `permanent_error` series did not change

#### Scenario: Series exist before any attempt
- **GIVEN** a freshly started worker that has processed nothing
- **WHEN** a client scrapes its metrics port
- **THEN** the body has a sample for each of the four `outcome` values

### Requirement: Destination response time is observed
The worker SHALL keep the histogram `webhook_delivery_duration_seconds` with no labels. Each
counted attempt that sent a request to the destination MUST add one observation: its recorded
duration, in seconds. This includes attempts that got an error status or timed out after the
request was sent. Attempts that sent nothing (rejected URL, unresolvable host, unreadable auth
header) and `abandoned` attempts MUST NOT add an observation. The buckets MUST be
`0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 20, 30` (plus `+Inf`).

#### Scenario: Answered attempt is observed
- **GIVEN** the value `C` of `webhook_delivery_duration_seconds_count`
- **WHEN** the worker sends one delivery that gets `200` and one that gets `503`
- **THEN** `webhook_delivery_duration_seconds_count` is `C + 2`

#### Scenario: Attempt that sent nothing is not observed
- **GIVEN** a due delivery whose destination host resolves to a private address and `ALLOW_PRIVATE_DESTINATIONS` is `false`
- **WHEN** the worker processes it
- **THEN** `webhook_delivery_duration_seconds_count` did not change and `outcome="permanent_error"` increased by `1`

### Requirement: Metrics never carry identifiers, URLs or payload data
The label names of every metric in the `webhook_` namespace MUST be exactly the ones named in this
capability (`result` and `outcome`, or none). Label values MUST come only from the fixed lists
above. No id, token, URL, host, header, query value, provider event id, signature, secret or part
of a body MUST appear anywhere in the output of either metrics endpoint. The output MAY also
contain the standard process and runtime metrics of the client library (`process_*`, `python_*`),
which carry no data from webhooks.

#### Scenario: Nothing sensitive in the metrics
- **GIVEN** an endpoint with token `T`, a destination with URL `https://hook.example/path?key=url-marker-777` and auth header value `Bearer dest-secret-888`, and an ingest request with body `payload-marker-555`, header `X-Event-Id: provider-id-999` and query `?q=query-marker-111`
- **WHEN** the event is delivered and a client scrapes the API's `/metrics` and the worker's metrics port
- **THEN** neither body contains `T`, `url-marker-777`, `hook.example`, `dest-secret-888`, `payload-marker-555`, `provider-id-999`, `query-marker-111`, the event id or the delivery id

#### Scenario: Labels are a closed set
- **WHEN** a client scrapes either metrics endpoint after ingest requests of every result and attempts of every outcome
- **THEN** every sample of a `webhook_` metric has no label other than `result`, `outcome` or `le`, and its value is one listed in this capability

### Requirement: Deleted events are counted
The worker SHALL keep the counter `webhook_events_deleted_total`, with no labels, and MUST increase
it by the number of events each retention batch deleted, after that batch commits. Deliveries and
attempts removed with those events MUST NOT be counted. A batch that fails or rolls back MUST NOT
change it. The series MUST be present from process start with the value `0`, and the worker's
metrics port SHALL serve it.

#### Scenario: Deleted events increase the counter
- **GIVEN** three expired events without deliveries and one expired event with two `succeeded` deliveries
- **WHEN** a retention sweep deletes them
- **THEN** `webhook_events_deleted_total` increased by `4`

#### Scenario: Kept events are not counted
- **GIVEN** only expired events that have a `pending` delivery
- **WHEN** a retention sweep runs
- **THEN** `webhook_events_deleted_total` did not change

#### Scenario: Failed batch is not counted
- **GIVEN** expired events and a database that is unreachable
- **WHEN** a retention sweep runs and fails
- **THEN** `webhook_events_deleted_total` did not change

#### Scenario: Served by the worker from the start
- **GIVEN** the worker runs with `WORKER_METRICS_PORT=9100` and has not deleted anything
- **WHEN** a client sends `GET /metrics` to port `9100` of the worker
- **THEN** the body has `# TYPE webhook_events_deleted_total counter` and the sample `webhook_events_deleted_total 0.0`

