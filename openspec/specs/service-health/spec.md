# service-health Specification

## Purpose
How the service reports whether it is running and can reach its database.
## Requirements
### Requirement: Health endpoint reports database reachability
The API SHALL expose `GET /health` that checks the process is serving requests and that the database
answers a trivial query within a bounded time. When the database answers, the endpoint MUST return
`200` with JSON body `{"status": "ok"}`. When the database cannot be reached or does not answer
within the timeout, the endpoint MUST return `503` with an `application/problem+json` body.

#### Scenario: Database reachable
- **GIVEN** the API is running and PostgreSQL accepts connections
- **WHEN** a client sends `GET /health`
- **THEN** the response status is `200`
- **AND** the `Content-Type` is `application/json`
- **AND** the body is `{"status": "ok"}`

#### Scenario: Database unreachable
- **GIVEN** the API is running and the database cannot be reached (stopped, wrong host, or refusing connections)
- **WHEN** a client sends `GET /health`
- **THEN** the response status is `503`
- **AND** the `Content-Type` is `application/problem+json`
- **AND** the body has `status` `503`, `title` `Service Unavailable` and a generic `detail` stating the database is unavailable

#### Scenario: Database check does not hang
- **GIVEN** the database accepts the TCP connection but does not answer the query
- **WHEN** a client sends `GET /health`
- **THEN** the API responds with `503` within the configured health-check timeout (default 2 seconds) plus a small margin

#### Scenario: API recovers when the database comes back
- **GIVEN** `GET /health` returned `503` because the database was down
- **WHEN** the database becomes reachable again and the client repeats `GET /health`
- **THEN** the response status is `200` without restarting the API

### Requirement: Health endpoint is public and leaks nothing
`GET /health` MUST NOT require any credential. Neither the success nor the failure response SHALL
contain the database URL, host, user, password, driver error messages or stack traces.

#### Scenario: No credentials required
- **GIVEN** a request without an `Authorization` header
- **WHEN** the client sends `GET /health` with the database reachable
- **THEN** the response status is `200`

#### Scenario: Failure response hides connection details
- **GIVEN** the database is unreachable and the configured database URL contains a username and password
- **WHEN** a client sends `GET /health`
- **THEN** the `503` response body contains neither the database host, the username, the password, nor the underlying driver exception text

### Requirement: Health endpoint appears in the OpenAPI document
`GET /health` SHALL be documented in `/openapi.json` with its `200` response model and its `503`
problem response.

#### Scenario: Documented in OpenAPI
- **WHEN** a client fetches `/openapi.json`
- **THEN** the document contains the path `/health` with method `get` and responses `200` and `503`

### Requirement: Local stack is healthy after startup
Starting the local stack with Docker Compose and applying migrations SHALL result in a healthy API.

#### Scenario: Compose up then health
- **GIVEN** a fresh clone with `.env` copied from `.env.example`
- **WHEN** the developer runs `docker compose up -d --build` and `docker compose run --rm api alembic upgrade head`
- **THEN** `GET http://localhost:8000/health` returns `200` with `{"status": "ok"}`
- **AND** `http://localhost:8080/status/200` (httpbin) returns `200`

