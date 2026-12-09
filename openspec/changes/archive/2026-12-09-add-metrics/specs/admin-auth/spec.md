## MODIFIED Requirements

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
