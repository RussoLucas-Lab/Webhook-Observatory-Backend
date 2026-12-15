# demo-mode Specification

## Purpose
A public demo instance with seeded data, visitor-triggered scenarios that write nothing of the visitor's, request limits and a single-container launcher.
## Requirements
### Requirement: Demo mode is off by default and then changes nothing
Unless `DEMO_MODE` is `true`, the routes under `/demo` SHALL NOT exist, no request MUST be rejected by
the limits of this capability, and the OpenAPI document MUST NOT mention any of them.

#### Scenario: Routes do not exist
- **GIVEN** `DEMO_MODE` is `false`
- **WHEN** a client sends `POST /demo/webhooks` or `POST /demo/receivers/success`
- **THEN** each response status is `404` problem+json

#### Scenario: No limits
- **GIVEN** `DEMO_MODE` is `false`
- **WHEN** one client sends 300 `GET /api/v1/projects` requests with a valid key within a minute
- **THEN** no response is `429`

### Requirement: Demo data is seeded without duplicates
The seed command SHALL create one project with three active endpoints, each linked to one active
destination whose URL is a demo receiver under `PUBLIC_BASE_URL`. Running it again MUST NOT duplicate
or change anything that already exists, except to update the destination URLs when `PUBLIC_BASE_URL`
changed. It MUST apply completely or not at all.

#### Scenario: First run
- **GIVEN** an empty, migrated database and `DEMO_MODE=true`
- **WHEN** the seed command runs
- **THEN** it ends with status 0
- **AND** the database has one project, three active endpoints and three active destinations, linked one to one

#### Scenario: Second run
- **GIVEN** the seed has run
- **WHEN** it runs again within the same hour
- **THEN** the number of projects, endpoints, destinations, events, deliveries and attempts does not change

#### Scenario: New public URL
- **GIVEN** the seed ran with `PUBLIC_BASE_URL=https://old.example.com`
- **WHEN** it runs with `PUBLIC_BASE_URL=https://new.example.com`
- **THEN** the three destination URLs start with `https://new.example.com/demo/receivers/`

### Requirement: Seeding is safe to run by mistake
The seed command SHALL refuse to run, writing nothing, when `DEMO_MODE` is not `true`. The ingest tokens
of the demo endpoints MUST NOT be printed, logged or returned.

#### Scenario: Refused outside demo mode
- **GIVEN** `DEMO_MODE=false`
- **WHEN** the seed command runs
- **THEN** it ends with a non-zero status and the database does not change

#### Scenario: Tokens are unknown to everyone
- **WHEN** the seed command runs with log capture at `DEBUG` level
- **THEN** neither its output nor its log records contain an ingest token or a token hash

### Requirement: The demo has rolling history
The seed command SHALL fill every completed hour of the last 7 days, or of the last `RETENTION_DAYS`
days if that is shorter, with at least one synthetic event that has finished deliveries and attempts.
Hours that are already filled MUST NOT change. The history MUST include succeeded deliveries, deliveries
that succeeded after retries, dead-lettered ones and one successful replay. The worker MUST NOT send any
seeded delivery.

#### Scenario: The dashboard has data
- **GIVEN** the seed has run with `RETENTION_DAYS=7`
- **WHEN** a client requests `GET /api/v1/stats/timeseries` for the last 6 days with `bucket=day`
- **THEN** every complete day has `events_received` greater than 0

#### Scenario: A gap is filled
- **GIVEN** the seed ran 48 hours ago and has not run since
- **WHEN** it runs again
- **THEN** each completed hour of the last 48 has at least one event
- **AND** the events that existed before, and are still retained, have not changed

#### Scenario: Seeded deliveries are not sent
- **GIVEN** the seed has run and no demo webhook was requested
- **WHEN** the worker runs
- **THEN** it claims no delivery

### Requirement: Visitors can trigger a predefined webhook
In demo mode, `POST /demo/webhooks` SHALL accept, without any credential, a JSON body with exactly the
member `scenario`, one of `success`, `recovers` or `dead_letter`, and respond `202` with `event_id` and
`scenario`. It MUST store one event on the endpoint of that scenario and queue its delivery like any
ingested event. Any other member or value MUST be rejected with `422`, storing nothing. If the demo
endpoint does not exist or is not active, the response MUST be `503` problem+json.

#### Scenario: Immediate success
- **GIVEN** demo mode with seeded data and a running worker
- **WHEN** a visitor sends `POST /demo/webhooks` with `{"scenario": "success"}`
- **THEN** the response status is `202` with an `event_id`
- **AND** the delivery of that event ends as `succeeded` with 1 attempt

#### Scenario: Recovers after failures
- **GIVEN** demo mode with seeded data and a running worker
- **WHEN** a visitor sends `POST /demo/webhooks` with `{"scenario": "recovers"}`
- **THEN** the delivery goes through `retry_scheduled` and ends as `succeeded` with 3 attempts

#### Scenario: Ends as dead letter
- **GIVEN** demo mode with seeded data and a running worker
- **WHEN** a visitor sends `POST /demo/webhooks` with `{"scenario": "dead_letter"}`
- **THEN** the delivery ends as `dead_letter` with 3 attempts and `dead_letter_reason` `max_attempts_exhausted`

#### Scenario: Invalid requests
- **WHEN** a visitor sends `POST /demo/webhooks` with `{}`, `{"scenario": "other"}` or `{"scenario": "success", "body": "hello"}`
- **THEN** each response status is `422` problem+json and no event is stored

#### Scenario: Data not seeded
- **GIVEN** demo mode and an empty database
- **WHEN** a visitor sends `POST /demo/webhooks` with `{"scenario": "success"}`
- **THEN** the response status is `503` problem+json

### Requirement: Nothing about the visitor is stored
The body, headers and query parameters of an event created by `POST /demo/webhooks` SHALL be written by
the server, and its `source_ip` MUST be `null`. No part of the visitor's request other than the scenario
MUST influence the event. The visitor's address MUST NOT be stored in the database.

#### Scenario: Request data is not kept
- **GIVEN** demo mode with seeded data
- **WHEN** a visitor sends `POST /demo/webhooks?note=visitor-text` with `{"scenario": "success"}`, `User-Agent: visitor-agent` and `X-Note: visitor-text`
- **THEN** `GET /api/v1/events/{event_id}` has `source_ip` `null` and contains neither `visitor-agent` nor `visitor-text`

### Requirement: Demo receivers simulate the destinations
In demo mode, `POST /demo/receivers/{scenario}` SHALL respond without credentials, without reading the
request body and without using the database: `success` with `200`; `recovers` with `503` while the header
`X-Webhook-Observatory-Attempt` is lower than 3, and `200` from then on; `dead_letter` always with `503`.
A missing or invalid attempt header MUST count as attempt 1. An unknown scenario MUST get `404`.

#### Scenario: Recovering receiver
- **WHEN** a client sends `POST /demo/receivers/recovers` with `X-Webhook-Observatory-Attempt` `1`, `2` and `3`
- **THEN** the response statuses are `503`, `503` and `200`

#### Scenario: Failing receiver
- **WHEN** a client sends `POST /demo/receivers/dead_letter` with `X-Webhook-Observatory-Attempt: 9`
- **THEN** the response status is `503`

#### Scenario: Unknown or garbage input
- **WHEN** a client sends `POST /demo/receivers/other`, and `POST /demo/receivers/recovers` with `X-Webhook-Observatory-Attempt: abc`
- **THEN** the response statuses are `404` and `503`

### Requirement: Requests are limited per client
In demo mode each client address SHALL be allowed at most 10 `POST /demo/webhooks` requests and at most
240 other requests per minute. A request over a limit MUST be rejected with `429` problem+json and a
`Retry-After` header in seconds, with no side effects. `GET /health`, the demo receivers and CORS
preflights MUST NOT be counted or limited.

#### Scenario: Too many demo webhooks
- **GIVEN** demo mode with seeded data
- **WHEN** one client sends 11 valid `POST /demo/webhooks` within the same minute
- **THEN** the first 10 responses are `202` and the last one is `429` problem+json with a `Retry-After` between 1 and 60
- **AND** 10 events were stored

#### Scenario: Limit resets
- **GIVEN** a client has reached its limit
- **WHEN** it sends another request after the time given in `Retry-After`
- **THEN** the response is not `429`

#### Scenario: Reads are limited too
- **WHEN** one client sends 241 `GET /api/v1/events` requests with the read-only key within the same minute
- **THEN** the last response is `429`

#### Scenario: Exempt routes
- **GIVEN** a client has reached its general limit
- **WHEN** it sends `GET /health` and `POST /demo/receivers/success`
- **THEN** both response statuses are `200`

#### Scenario: Browser can read the rejection
- **GIVEN** `CORS_ORIGINS=http://localhost:5173`
- **WHEN** a request with `Origin: http://localhost:5173` is rejected with `429`
- **THEN** the response has `Access-Control-Allow-Origin: http://localhost:5173`
- **AND** `Access-Control-Expose-Headers` contains `Retry-After` and `X-Request-ID`

### Requirement: Clients are counted separately and within bounded memory
One client reaching its limit SHALL NOT affect another one, while the number of addresses being tracked
is at most 10,000 per minute; further addresses MAY share one limit, so that memory stays bounded. IPv6
addresses in the same `/64` network MUST count as one client.

#### Scenario: Clients are independent
- **GIVEN** client A has reached its limit
- **WHEN** client B sends `POST /demo/webhooks` with a valid body
- **THEN** the response status is `202`

#### Scenario: One IPv6 network is one client
- **GIVEN** a client at `2001:db8:0:1::1` has reached its limit
- **WHEN** requests arrive from `2001:db8:0:1::2` and from `2001:db8:0:2::1`
- **THEN** the first one gets `429` and the second one does not

#### Scenario: Many addresses
- **WHEN** requests arrive from 20,000 different addresses within the same minute
- **THEN** at most 10,001 counters exist

### Requirement: The client address comes from a trusted source
The client address used for the limits SHALL be the value of the request header named by
`CLIENT_IP_HEADER` when that setting is not empty and the request has exactly one such header holding a
valid IP address; in any other case it MUST be the address of the TCP peer. `X-Forwarded-For` MUST NOT
be used unless it is the configured header. The address MUST NOT appear in application log events.

#### Scenario: Forged forwarding header
- **GIVEN** `CLIENT_IP_HEADER` is empty
- **WHEN** one client sends 11 valid `POST /demo/webhooks` within a minute, each with a different `X-Forwarded-For`
- **THEN** the last response is `429`

#### Scenario: Configured header
- **GIVEN** `CLIENT_IP_HEADER=CF-Connecting-IP`
- **WHEN** requests arrive from the same proxy with `CF-Connecting-IP` `198.51.100.1` and `198.51.100.2`
- **THEN** they count as two clients

#### Scenario: Unusable value
- **GIVEN** `CLIENT_IP_HEADER=CF-Connecting-IP`
- **WHEN** requests arrive without that header, with `not-an-ip` or with the header repeated
- **THEN** they count against the address of the TCP peer

### Requirement: Demo webhooks are capped for everybody together
In demo mode `POST /demo/webhooks` SHALL accept at most 60 webhooks per clock hour (UTC), whatever the
number of clients, and the count MUST survive a restart. Over the cap it MUST respond `429` problem+json,
store nothing, and give in `Retry-After` the seconds until the next hour. Requests handled at the same
instant MAY exceed the cap by at most the number of simultaneous requests. Seeded events MUST NOT count.

#### Scenario: Cap reached by several clients
- **GIVEN** 60 demo webhooks were accepted in the current hour from different addresses
- **WHEN** a new client sends `POST /demo/webhooks` with a valid body
- **THEN** the response status is `429` problem+json with a `Retry-After` between 1 and 3600
- **AND** no event is stored

#### Scenario: Restart does not reset the cap
- **GIVEN** the cap was reached in the current hour
- **WHEN** the API restarts and a client sends `POST /demo/webhooks` with a valid body
- **THEN** the response status is `429`

### Requirement: One command runs the whole demo
`python -m app.demo` SHALL apply pending migrations, run the seed, and then run the API on `PORT` and the
worker until it is told to stop. If the migrations or the seed fail, it MUST exit with a non-zero status
without starting the API. If the API or the worker exits by itself, it MUST stop the other one and exit
with a non-zero status. On `SIGTERM` it MUST stop both gracefully. It MUST refuse to start when
`DEMO_MODE` is not `true`.

#### Scenario: Clean start
- **GIVEN** an empty database and a valid demo configuration
- **WHEN** `python -m app.demo` runs
- **THEN** `GET /health` answers `200` on `PORT`
- **AND** a `success` demo webhook ends as `succeeded`

#### Scenario: Worker dies
- **GIVEN** the demo is running
- **WHEN** the worker process is killed
- **THEN** the API stops and the command exits with a non-zero status

#### Scenario: Graceful stop
- **GIVEN** the demo is running
- **WHEN** the command receives `SIGTERM`
- **THEN** the API and the worker stop and the command exits with status 0

#### Scenario: Database unreachable
- **GIVEN** `DATABASE_URL` points to a closed port
- **WHEN** `python -m app.demo` runs
- **THEN** it exits with a non-zero status, the API never listens, and the output does not contain the database password

### Requirement: OpenAPI describes demo mode
In demo mode the OpenAPI document SHALL include `POST /demo/webhooks` and
`POST /demo/receivers/{scenario}` without a security requirement, and every operation subject to a limit
MUST declare `429` with the `ProblemDetail` schema.

#### Scenario: 429 declared where it can happen
- **GIVEN** demo mode
- **WHEN** a test walks every operation of `/openapi.json`
- **THEN** every operation except `GET /health` and `POST /demo/receivers/{scenario}` declares `429`

