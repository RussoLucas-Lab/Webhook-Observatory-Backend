# admin-auth Specification

## Purpose
How the admin API is protected by a single Bearer key and what rejected requests receive.
## Requirements
### Requirement: Admin API routes require the admin API key
Every route under `/api/v1`, and `GET /metrics`, SHALL require the header
`Authorization: Bearer <ADMIN_API_KEY>`. The scheme name `Bearer` MUST be matched
case-insensitively. A request with valid credentials MUST be processed normally. A request to
`/metrics` without valid credentials MUST get the same `401` as a request to `/api/v1` (see
"Rejected credentials get a uniform 401"). Every other route outside `/api/v1` (such as `/health`
and the ingest routes) MUST NOT require the admin API key.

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
The API SHALL reject a request to `/api/v1` when the `Authorization` header is missing, does not
use the `Bearer` scheme, has an empty credential, or carries a key different from `ADMIN_API_KEY`,
responding `401` with an
`application/problem+json` body and the header `WWW-Authenticate: Bearer`. The status, headers and
body MUST be identical for all of these cases, so a client cannot tell which check failed. The only
exception is the `X-Request-ID` header of the `request-correlation` capability: it identifies the
request, not the failure, so its value differs between requests and MUST NOT depend on which check
failed. The request MUST NOT reach the route handler (no side effects).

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

