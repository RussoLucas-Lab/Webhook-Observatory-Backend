# worker-process Specification

## Purpose
How the background worker process starts, idles and shuts down.
## Requirements
### Requirement: Worker process starts and idles
The worker SHALL be started with `python -m app.worker`, load the same settings as the API, log a
start message (without secret values) and then loop. Each iteration SHALL claim and process due
deliveries (see the `delivery-dispatch` capability). When an iteration claimed fewer deliveries
than `WORKER_BATCH_SIZE`, the worker MUST wait `WORKER_POLL_INTERVAL_SECONDS` before the next
iteration; when it claimed a full batch it MUST start the next iteration without waiting.

#### Scenario: Worker starts
- **GIVEN** valid settings
- **WHEN** the worker is started
- **THEN** it logs a `worker.started` message and keeps running

#### Scenario: Worker refuses invalid configuration
- **GIVEN** `DATABASE_URL` is missing
- **WHEN** the worker is started
- **THEN** it exits with a non-zero status and an error naming `DATABASE_URL`

#### Scenario: Idle when there is no work
- **GIVEN** no due deliveries and `WORKER_POLL_INTERVAL_SECONDS` is `1`
- **WHEN** the worker runs for 3 seconds
- **THEN** it makes no outbound request and keeps running

#### Scenario: Backlog drained without waiting
- **GIVEN** `WORKER_BATCH_SIZE` is `2`, `WORKER_POLL_INTERVAL_SECONDS` is `60`, and five due deliveries to a destination that answers `200`
- **WHEN** the worker is started
- **THEN** all five deliveries are `succeeded` well before 60 seconds have passed

### Requirement: Worker shuts down gracefully
On `SIGTERM` or `SIGINT` the worker SHALL stop claiming new deliveries at the next opportunity
(without waiting for a full poll interval), let the attempts already in flight finish and record
their results, log a `worker.stopping` message, release its resources (database connections and
the HTTP client) and exit with status `0`.

#### Scenario: Stop signal
- **GIVEN** the worker is running and idling in its poll wait
- **WHEN** it receives `SIGTERM` (e.g. `docker compose stop worker`)
- **THEN** it logs `worker.stopping` and exits with status `0` well before the Compose stop timeout

#### Scenario: Stop requested programmatically
- **GIVEN** the worker loop is running with a poll interval of 60 seconds
- **WHEN** a stop is requested through its shutdown mechanism
- **THEN** the loop returns within 1 second

#### Scenario: In-flight attempt finishes on stop
- **GIVEN** the worker has sent an attempt to a destination that answers `200` after 2 seconds
- **WHEN** a stop is requested while the request is in flight
- **THEN** the worker waits for the response, the delivery becomes `succeeded` with its attempt recorded, and only then the loop returns
- **AND** no further delivery is claimed after the stop request

### Requirement: Worker survives transient failures
The worker SHALL keep running when claiming or finishing deliveries fails (for example, when the
database is unreachable): it MUST log a warning without secrets, wait the poll interval and try
again. Deliveries MUST NOT be lost: a delivery that was not claimed keeps its status (`pending` or
`retry_scheduled`) and is claimed once the database is reachable again; a delivery whose result
could not be recorded stays `processing` until its lease expires and is then recovered and
attempted again (see "Expired leases are recovered" in the `delivery-dispatch` capability), so the
destination may receive it more than once.

#### Scenario: Database unavailable during a claim
- **GIVEN** the worker is running and the database becomes unreachable
- **WHEN** the next claim fails
- **THEN** the worker logs a `worker.claim_failed` warning and keeps running
- **AND** when the database is reachable again, due `pending` and `retry_scheduled` deliveries are claimed and delivered

#### Scenario: Database unavailable while recording a result
- **GIVEN** the worker sent attempt `1` of delivery `L` (`max_attempts` `5`) to a destination that answers `200`
- **AND** the database is unreachable when the result is recorded
- **WHEN** the database is reachable again and `L`'s lease has expired
- **THEN** the worker logged a `worker.finish_failed` warning and kept running
- **AND** attempt `1` is `abandoned`, the destination receives a second request with the same `Idempotency-Key`, and `L` becomes `succeeded` with `attempt_count` `2`

