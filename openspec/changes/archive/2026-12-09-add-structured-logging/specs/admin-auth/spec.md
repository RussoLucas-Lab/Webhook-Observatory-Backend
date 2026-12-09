## MODIFIED Requirements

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
