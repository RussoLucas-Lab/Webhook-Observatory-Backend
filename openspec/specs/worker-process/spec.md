# worker-process Specification

## Purpose
How the background worker process starts, idles and shuts down.
## Requirements
### Requirement: Worker process starts and idles
The worker SHALL be started with `python -m app.worker`, load the same settings as the API, log a
start message (without secret values) and then loop, waiting `WORKER_POLL_INTERVAL_SECONDS` between
iterations. In this change an iteration performs no delivery work.

#### Scenario: Worker starts
- **GIVEN** valid settings
- **WHEN** the worker is started
- **THEN** it logs a `worker.started` message and keeps running

#### Scenario: Worker refuses invalid configuration
- **GIVEN** `DATABASE_URL` is missing
- **WHEN** the worker is started
- **THEN** it exits with a non-zero status and an error naming `DATABASE_URL`

### Requirement: Worker shuts down gracefully
On `SIGTERM` or `SIGINT` the worker SHALL stop its loop at the next opportunity (without waiting
for a full poll interval), log a `worker.stopping` message, release its resources and exit with
status `0`.

#### Scenario: Stop signal
- **GIVEN** the worker is running and idling in its poll wait
- **WHEN** it receives `SIGTERM` (e.g. `docker compose stop worker`)
- **THEN** it logs `worker.stopping` and exits with status `0` well before the Compose stop timeout

#### Scenario: Stop requested programmatically
- **GIVEN** the worker loop is running with a poll interval of 60 seconds
- **WHEN** a stop is requested through its shutdown mechanism
- **THEN** the loop returns within 1 second

