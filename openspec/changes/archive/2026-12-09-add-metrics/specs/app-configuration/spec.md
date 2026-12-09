## ADDED Requirements

### Requirement: Worker metrics port is validated
`WORKER_METRICS_PORT` (the TCP port on which the worker serves its metrics) MUST be an integer that
is either `0` (metrics server disabled) or between `1024` and `65535` (default `9100`). An invalid
value MUST make the process refuse to start with an error that names `WORKER_METRICS_PORT`. The
API process reads the setting but does not use it. `.env.example` SHALL list it.

#### Scenario: Default port
- **GIVEN** `WORKER_METRICS_PORT` is not set
- **WHEN** settings are loaded
- **THEN** `WORKER_METRICS_PORT` is `9100`

#### Scenario: Disabled
- **GIVEN** `WORKER_METRICS_PORT=0`
- **WHEN** settings are loaded
- **THEN** loading succeeds and `WORKER_METRICS_PORT` is `0`

#### Scenario: Invalid port
- **GIVEN** `WORKER_METRICS_PORT` is `80`, `65536`, `-1` or `metrics`
- **WHEN** the API or the worker starts
- **THEN** startup fails with an error that names `WORKER_METRICS_PORT`

#### Scenario: Listed in the example file
- **WHEN** the developer reads `.env.example`
- **THEN** it has a `WORKER_METRICS_PORT` line
