# admin-auth Specification

## Purpose
How the admin API is protected by a single Bearer key and what rejected requests receive.
## Requirements
### Requirement: Admin API routes require the admin API key
Every route under `/api/v1`, and `GET /metrics`, SHALL require the header `Authorization: Bearer <key>`,
where `<key>` is `ADMIN_API_KEY` or the configured `READONLY_API_KEY` (limited as defined in "The
read-only key can only read"). The scheme name MUST be matched case-insensitively. A request with the
admin API key MUST be processed normally. `/metrics` MUST reject invalid credentials with the same `401`
as `/api/v1`. Every other route MUST NOT require an API key.

#### Scenario: Valid key accepted
- **GIVEN** the API runs with a configured `ADMIN_API_KEY`
- **WHEN** a client sends `GET /api/v1/projects` with `Authorization: Bearer <ADMIN_API_KEY>`
- **THEN** the response status is `200`

#### Scenario: Scheme is case-insensitive
- **WHEN** a client sends `GET /api/v1/projects` with `Authorization: bearer <ADMIN_API_KEY>`
- **THEN** the response status is `200`

#### Scenario: Health stays public
- **WHEN** a client sends `GET /health` without an `Authorization` header
- **THEN** the response is not `401`

#### Scenario: Every admin route is protected
- **GIVEN** the list of all routes registered under `/api/v1` (taken from the application's routes, not hard-coded), plus `GET /metrics`
- **WHEN** a client calls each of them without an `Authorization` header
- **THEN** every response is `401`

#### Scenario: Metrics reject a wrong key like the admin API
- **WHEN** a client sends `GET /metrics` and `GET /api/v1/projects`, each with `Authorization: Bearer wrong-key`
- **THEN** both responses are `401` with the same body and the same `WWW-Authenticate` header

### Requirement: Rejected credentials get a uniform 401
The API SHALL respond `401` with an `application/problem+json` body and `WWW-Authenticate: Bearer` when
the `Authorization` header is missing, does not use the `Bearer` scheme, has an empty credential, or
carries a key that is neither `ADMIN_API_KEY` nor the configured `READONLY_API_KEY`. Status, headers and
body MUST be identical for all of these cases, apart from the value of `X-Request-ID`. The request MUST
NOT reach the route handler (no side effects).

#### Scenario: Missing header
- **WHEN** a client sends `GET /api/v1/projects` without an `Authorization` header
- **THEN** the response status is `401`
- **AND** the `Content-Type` is `application/problem+json` with `status` `401` and `title` `Unauthorized`
- **AND** the response has the header `WWW-Authenticate: Bearer`

#### Scenario: Wrong scheme
- **WHEN** a client sends `GET /api/v1/projects` with `Authorization: Basic <ADMIN_API_KEY>`
- **THEN** the response status is `401` with `WWW-Authenticate: Bearer`

#### Scenario: Wrong key
- **WHEN** a client sends `GET /api/v1/projects` with `Authorization: Bearer not-the-right-key`
- **THEN** the response status is `401` with `WWW-Authenticate: Bearer`

#### Scenario: Empty credential
- **WHEN** a client sends `GET /api/v1/projects` with `Authorization: Bearer ` (no key)
- **THEN** the response status is `401` with `WWW-Authenticate: Bearer`

#### Scenario: Non-ASCII credential
- **WHEN** a client sends `GET /api/v1/projects` with an `Authorization` header whose value is `Bearer ` followed by non-ASCII bytes (for example `ñandú` encoded as latin-1)
- **THEN** the response status is `401`, not `500`

#### Scenario: All failures look the same
- **WHEN** a client sends the missing-header, wrong-scheme and wrong-key requests above
- **THEN** the three responses have the same status, the same `WWW-Authenticate` header and the same body
- **AND** their headers are identical apart from the value of `X-Request-ID`

#### Scenario: Unauthenticated write has no effect
- **WHEN** a client sends `POST /api/v1/projects` with a valid body and a wrong key
- **THEN** the response status is `401`
- **AND** a subsequent authenticated `GET /api/v1/projects` returns no items

#### Scenario: Read-only key when none is configured
- **GIVEN** `READONLY_API_KEY` is not set
- **WHEN** a client sends `GET /api/v1/projects` with `Authorization: Bearer some-read-only-key-0123456789abcdef`
- **THEN** the response is the same `401` as for any other wrong key

### Requirement: The admin API key is never exposed
The admin API key and the `Authorization` header value SHALL NOT appear in any HTTP response body
or header, nor in log records emitted by the API.

#### Scenario: Wrong key not echoed
- **WHEN** a client sends `Authorization: Bearer leaked-candidate-key-0001`
- **THEN** the `401` response does not contain `leaked-candidate-key-0001`

#### Scenario: Key not logged
- **GIVEN** log capture at `DEBUG` level
- **WHEN** a client sends one request with the valid key and one with a wrong key
- **THEN** no captured log record contains the valid key or the wrong key

### Requirement: OpenAPI documents the Bearer security scheme
The OpenAPI document SHALL declare an HTTP `bearer` security scheme and every `/api/v1` operation
MUST reference it, so interactive docs can send the key. Operations outside `/api/v1` MUST NOT
reference it.

#### Scenario: Security scheme in OpenAPI
- **WHEN** a client fetches `/openapi.json`
- **THEN** `components.securitySchemes` contains a scheme with `type` `http` and `scheme` `bearer`
- **AND** every operation whose path starts with `/api/v1` lists that scheme in `security`
- **AND** the `/health` operation does not list it

### Requirement: The read-only key can only read
When `READONLY_API_KEY` is configured, a request that carries it SHALL be processed normally if it is a
`GET` under `/api/v1`. Any other method under `/api/v1`, and `GET /metrics`, MUST be rejected with
`403` problem+json before the route handler runs, with no side effects. The rejection MUST NOT depend
on whether the addressed resource exists, and MUST NOT carry a `WWW-Authenticate` header. Routes added
later MUST follow the same rule without any declaration of their own.

#### Scenario: Reading is allowed
- **GIVEN** `READONLY_API_KEY` is configured and a project exists
- **WHEN** a client sends `GET /api/v1/projects` with the read-only key
- **THEN** the response status is `200` and lists the project

#### Scenario: Every write is rejected
- **GIVEN** the list of all non-`GET` routes registered under `/api/v1` (taken from the application's routes, not hard-coded)
- **WHEN** a client calls each of them with the read-only key and no body
- **THEN** every response is `403` with `Content-Type: application/problem+json` and `detail` `This API key is read-only.`

#### Scenario: Every read is open
- **GIVEN** the list of all `GET` routes registered under `/api/v1` (taken from the application's routes, not hard-coded)
- **WHEN** a client calls each of them with the read-only key
- **THEN** no response is `401` or `403`

#### Scenario: A rejected write changes nothing
- **GIVEN** an active endpoint `E` with a stored event
- **WHEN** a client sends, with the read-only key, `POST /api/v1/endpoints/E/revoke`, `POST /api/v1/projects` with a valid body and a replay of the event
- **THEN** every response is `403`
- **AND** `E` is still `active`, and there are no new projects and no new deliveries

#### Scenario: Unknown resources look the same
- **WHEN** a client sends `PATCH /api/v1/projects/{id}` with the read-only key, for an existing id and for an unknown one
- **THEN** both responses are `403` with the same `detail`

#### Scenario: Metrics stay admin-only
- **WHEN** a client sends `GET /metrics` with the read-only key
- **THEN** the response status is `403` problem+json and the body contains no metric

### Requirement: A client can ask what its key allows
`GET /api/v1/access` SHALL return `200` with a JSON object with exactly the member `access`, whose
value is `admin` for the admin API key and `read_only` for the read-only key. Without valid credentials
it MUST return the uniform `401`. It MUST NOT return any part of a key.

#### Scenario: Admin key
- **WHEN** a client sends `GET /api/v1/access` with the admin API key
- **THEN** the response status is `200` with the body `{"access": "admin"}`

#### Scenario: Read-only key
- **GIVEN** `READONLY_API_KEY` is configured
- **WHEN** a client sends `GET /api/v1/access` with it
- **THEN** the response status is `200` with the body `{"access": "read_only"}`

#### Scenario: No key
- **WHEN** a client sends `GET /api/v1/access` without an `Authorization` header
- **THEN** the response status is `401` with `WWW-Authenticate: Bearer`

### Requirement: The read-only key is handled like a credential
The value of `READONLY_API_KEY` SHALL NOT appear in any HTTP response nor in log records emitted by the
API, although an operator may choose to publish it.

#### Scenario: Not echoed or logged
- **GIVEN** log capture at `DEBUG` level and a configured `READONLY_API_KEY`
- **WHEN** a client sends one accepted read and one rejected write with it
- **THEN** neither the responses nor the captured log records contain the key

### Requirement: OpenAPI documents the read-only rejection
The OpenAPI document SHALL declare `403` with the `ProblemDetail` schema on `GET /metrics` and on every
`/api/v1` operation whose method is not `GET`, and on no other operation.

#### Scenario: 403 only where it can happen
- **WHEN** a test walks every operation of `/openapi.json`
- **THEN** exactly `GET /metrics` and the non-`GET` operations under `/api/v1` declare `403`

### Requirement: The request id does not reveal why credentials were rejected
The value of `X-Request-ID` SHALL NOT depend on which credential check failed. It is the only header
that differs between two rejections (see the `request-correlation` capability).

#### Scenario: A client-supplied id is kept for every kind of failure
- **WHEN** a client sends `GET /api/v1/projects` with `X-Request-ID: same-id` without a key, with a wrong scheme and with a wrong key
- **THEN** the three `401` responses have exactly the same headers and body

