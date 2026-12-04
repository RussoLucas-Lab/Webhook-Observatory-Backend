# ingest-endpoints Specification

## Purpose
How ingest endpoints are created, read, listed, updated and revoked, and how their secret tokens are protected.
## Requirements
### Requirement: Endpoint representation
An ingest endpoint SHALL be represented in admin responses as a JSON object with exactly the members
`id` (UUID), `project_id` (UUID), `name` (string), `token_prefix` (string of 8 characters equal to
the first 8 characters of the endpoint's token), `status` (one of `active`, `disabled`, `revoked`),
`created_at`, `updated_at` (ISO 8601 timestamps with UTC offset) and `revoked_at` (ISO 8601 timestamp
with UTC offset, or `null`). `revoked_at` MUST be `null` unless `status` is `revoked`, and MUST be set
when it is. The only exception is the create response, defined below. All examples below assume a
valid admin key is sent.

#### Scenario: Response shape
- **GIVEN** an endpoint exists
- **WHEN** a client sends `GET /api/v1/endpoints/{id}`
- **THEN** the body has exactly the keys `id`, `project_id`, `name`, `token_prefix`, `status`, `created_at`, `updated_at`, `revoked_at`
- **AND** `created_at` and `updated_at` parse as timezone-aware ISO 8601 timestamps in UTC
- **AND** `revoked_at` is `null` and `status` is `active`

### Requirement: Create an endpoint with a one-time token
`POST /api/v1/projects/{project_id}/endpoints` SHALL accept a JSON body with a required `name`
(string, 1 to 120 characters; not unique) and nothing else; any other member (including `status` or
`token`) MUST be rejected with `422`. On success it SHALL generate a new random token, store the
endpoint with `status` `active`, and respond `201` with the endpoint representation plus two extra
members: `token` (the full token) and `ingest_url` (the value of `PUBLIC_BASE_URL` without a trailing
slash, followed by `/ingest/` and the token). The token MUST be at least 43 characters drawn from the
URL-safe alphabet `A–Z a–z 0–9 - _`, so it can appear in a URL path without encoding. The `201`
response MUST carry `Cache-Control: no-store`. `created_at` MUST equal `updated_at` on creation.

#### Scenario: Create returns token and ingest URL once
- **GIVEN** a project `P` exists and `PUBLIC_BASE_URL` is `http://localhost:8000`
- **WHEN** a client sends `POST /api/v1/projects/P/endpoints` with `{"name": "Stripe"}`
- **THEN** the response status is `201` with `Cache-Control: no-store`
- **AND** the body contains `project_id` `P`, `name` `Stripe`, `status` `active`, `revoked_at` `null` and `created_at` equal to `updated_at`
- **AND** `token` is at least 43 characters of `[A-Za-z0-9_-]`
- **AND** `ingest_url` equals `http://localhost:8000/ingest/` followed by `token`
- **AND** `token_prefix` equals the first 8 characters of `token`

#### Scenario: Base URL with trailing slash
- **GIVEN** `PUBLIC_BASE_URL` is `https://hooks.example.com/`
- **WHEN** a client creates an endpoint
- **THEN** `ingest_url` starts with `https://hooks.example.com/ingest/` (no double slash)

#### Scenario: Tokens are unique per endpoint
- **GIVEN** a project `P` exists
- **WHEN** a client creates two endpoints in `P` with the same name
- **THEN** both responses are `201` with different `id` and different `token`

#### Scenario: Unknown project
- **WHEN** a client sends `POST /api/v1/projects/6f1c3a7e-0000-4000-8000-000000000000/endpoints` with `{"name": "Stripe"}` and no such project exists
- **THEN** the response status is `404` problem+json
- **AND** no endpoint is stored

#### Scenario: Malformed project id
- **WHEN** a client sends `POST /api/v1/projects/not-a-uuid/endpoints` with `{"name": "Stripe"}`
- **THEN** the response status is `422` problem+json with an `errors` item whose `loc` ends with `"project_id"`

#### Scenario: Invalid name
- **WHEN** a client sends `POST /api/v1/projects/P/endpoints` with `{}`, `{"name": ""}`, `{"name": null}` or a `name` of 121 characters
- **THEN** each response status is `422` problem+json with an `errors` item whose `loc` ends with `"name"`

#### Scenario: Name of maximum length
- **WHEN** a client sends `POST /api/v1/projects/P/endpoints` with a `name` of exactly 120 characters
- **THEN** the response status is `201`

#### Scenario: Client cannot choose token or status
- **WHEN** a client sends `POST /api/v1/projects/P/endpoints` with `{"name": "Stripe", "token": "my-own-token"}` or `{"name": "Stripe", "status": "disabled"}`
- **THEN** the response status is `422` and no endpoint is stored

### Requirement: The token is never disclosed again
After the create response, the token SHALL NOT be retrievable through the API: no response of the
get, list, update or revoke operations MUST contain the token, the `ingest_url`, or any hash of the
token. The system MUST NOT store the token itself; it stores only a one-way SHA-256 hash of it (plus
the 8-character prefix). The token MUST NOT appear in log records emitted by the API.

#### Scenario: Token absent from later responses
- **GIVEN** an endpoint was created and its `token` captured from the create response
- **WHEN** a client calls get, list, patch (`{"name": "Renamed"}`) and revoke on it
- **THEN** none of the response bodies contains the token string, nor the members `token`, `ingest_url` or `token_hash`

#### Scenario: Database holds only the hash
- **GIVEN** an endpoint was created and its `token` captured from the create response
- **WHEN** the stored `ingest_endpoints` row is read directly from the database
- **THEN** no column contains the token string
- **AND** the stored token hash equals the lowercase hex SHA-256 of the token's UTF-8 bytes

#### Scenario: Token not logged
- **GIVEN** log capture at `DEBUG` level
- **WHEN** a client creates an endpoint
- **THEN** no captured log record contains the returned token

### Requirement: Get an endpoint by id
`GET /api/v1/endpoints/{endpoint_id}` SHALL return `200` with the endpoint, whatever its status. A
well-formed UUID that matches no endpoint MUST return `404` problem+json; a malformed id MUST return
`422` problem+json.

#### Scenario: Existing endpoint
- **GIVEN** an endpoint exists with id `E`
- **WHEN** a client sends `GET /api/v1/endpoints/E`
- **THEN** the response status is `200` and the body is that endpoint

#### Scenario: Revoked endpoint is still readable
- **GIVEN** endpoint `E` has been revoked
- **WHEN** a client sends `GET /api/v1/endpoints/E`
- **THEN** the response status is `200` with `status` `revoked` and a non-null `revoked_at`

#### Scenario: Unknown endpoint
- **WHEN** a client sends `GET /api/v1/endpoints/6f1c3a7e-0000-4000-8000-000000000000` and no such endpoint exists
- **THEN** the response status is `404` problem+json

#### Scenario: Malformed endpoint id
- **WHEN** a client sends `GET /api/v1/endpoints/not-a-uuid`
- **THEN** the response status is `422` problem+json with an `errors` item whose `loc` ends with `"endpoint_id"`

### Requirement: List the endpoints of a project
`GET /api/v1/projects/{project_id}/endpoints` SHALL return only the endpoints of that project, in
every status (`active`, `disabled` and `revoked`), following the pagination contract (see the
`pagination` capability): newest first, `limit`/`cursor` parameters, `{items, next_cursor}` body and
`422` on invalid parameters. An unknown project MUST return `404` problem+json; a malformed project
id MUST return `422` problem+json.

#### Scenario: Newest first, scoped to the project
- **GIVEN** project `P` has endpoints `A`, `B`, `C` created in that order and project `Q` has endpoint `X`
- **WHEN** a client sends `GET /api/v1/projects/P/endpoints`
- **THEN** `items` lists `C`, `B`, `A` in that order and `next_cursor` is `null`
- **AND** `X` is not listed

#### Scenario: All statuses are listed
- **GIVEN** project `P` has one active, one disabled and one revoked endpoint
- **WHEN** a client sends `GET /api/v1/projects/P/endpoints`
- **THEN** `items` contains all three with their respective `status`

#### Scenario: Empty project
- **GIVEN** project `P` exists and has no endpoints
- **WHEN** a client sends `GET /api/v1/projects/P/endpoints`
- **THEN** the response status is `200` with `{"items": [], "next_cursor": null}`

#### Scenario: Walking pages
- **GIVEN** project `P` has 5 endpoints
- **WHEN** a client sends `GET /api/v1/projects/P/endpoints?limit=2` and follows `next_cursor` until it is `null`
- **THEN** it receives pages of 2, 2 and 1 items, all 5 endpoints exactly once, newest first

#### Scenario: Invalid pagination parameter
- **WHEN** a client sends `GET /api/v1/projects/P/endpoints?limit=0`
- **THEN** the response status is `422` with an `errors` item whose `loc` ends with `"limit"`

#### Scenario: Unknown project
- **WHEN** a client sends `GET /api/v1/projects/6f1c3a7e-0000-4000-8000-000000000000/endpoints` and no such project exists
- **THEN** the response status is `404` problem+json

### Requirement: Partially update an endpoint
`PATCH /api/v1/endpoints/{endpoint_id}` SHALL accept a JSON body with optional members `name` (same
rules as on create, not `null`) and `status` (only `active` or `disabled`, not `null`), and change only
the members present. Any other member, and `status` `revoked`, MUST be rejected with `422`. The
response is `200` with the updated endpoint. Disabling is reversible: an endpoint can move between
`active` and `disabled` any number of times. `updated_at` MUST change only when at least one stored
value actually changes; `created_at` and `token_prefix` MUST never change. Unknown ids MUST return
`404` problem+json and malformed ids `422` problem+json.

#### Scenario: Rename
- **GIVEN** an active endpoint named `Stripe`
- **WHEN** a client sends `PATCH /api/v1/endpoints/{id}` with `{"name": "Stripe live"}`
- **THEN** the response status is `200` with `name` `Stripe live` and `status` `active`
- **AND** `updated_at` is later than before and `created_at` is unchanged

#### Scenario: Disable and re-enable
- **GIVEN** an active endpoint `E`
- **WHEN** a client sends `PATCH /api/v1/endpoints/E` with `{"status": "disabled"}`
- **THEN** the response status is `200` with `status` `disabled` and `revoked_at` `null`
- **WHEN** the client then sends `PATCH /api/v1/endpoints/E` with `{"status": "active"}`
- **THEN** the response status is `200` with `status` `active`

#### Scenario: Empty body and same values are no-ops
- **GIVEN** an active endpoint named `Stripe`
- **WHEN** a client sends `PATCH /api/v1/endpoints/{id}` with `{}` and then with `{"name": "Stripe", "status": "active"}`
- **THEN** both responses are `200` and `updated_at` equals its previous value

#### Scenario: Status revoked is not accepted by PATCH
- **GIVEN** an active endpoint `E`
- **WHEN** a client sends `PATCH /api/v1/endpoints/E` with `{"status": "revoked"}`
- **THEN** the response status is `422` problem+json with an `errors` item whose `loc` ends with `"status"`
- **AND** the endpoint is still `active`

#### Scenario: Invalid values rejected
- **WHEN** a client sends `PATCH /api/v1/endpoints/{id}` with `{"name": null}`, `{"name": ""}`, `{"status": null}`, `{"status": "paused"}` or `{"token_prefix": "abcdefgh"}`
- **THEN** each response status is `422` problem+json and the stored endpoint is unchanged

#### Scenario: Update unknown endpoint
- **WHEN** a client sends `PATCH /api/v1/endpoints/6f1c3a7e-0000-4000-8000-000000000000` with `{"name": "X"}` and no such endpoint exists
- **THEN** the response status is `404` problem+json

#### Scenario: Update with malformed id
- **WHEN** a client sends `PATCH /api/v1/endpoints/not-a-uuid` with `{"name": "X"}`
- **THEN** the response status is `422` problem+json

### Requirement: Revoke an endpoint permanently
`POST /api/v1/endpoints/{endpoint_id}/revoke` (no body) SHALL set the endpoint's `status` to `revoked`
and `revoked_at` to the current time, and respond `200` with the endpoint. It MUST work from `active`
and from `disabled`. Revocation is final: no operation MUST ever change a revoked endpoint's status
again. Revoking an already revoked endpoint MUST respond `200` with the endpoint unchanged (same
`revoked_at` and `updated_at`). Any `PATCH` on a revoked endpoint, including `{}`, MUST be rejected
with `409` problem+json and change nothing. Unknown ids MUST return `404` problem+json and malformed
ids `422` problem+json.

#### Scenario: Revoke an active endpoint
- **GIVEN** an active endpoint `E`
- **WHEN** a client sends `POST /api/v1/endpoints/E/revoke`
- **THEN** the response status is `200` with `status` `revoked`, a non-null `revoked_at`, and `updated_at` equal to `revoked_at`

#### Scenario: Revoke a disabled endpoint
- **GIVEN** a disabled endpoint `E`
- **WHEN** a client sends `POST /api/v1/endpoints/E/revoke`
- **THEN** the response status is `200` with `status` `revoked`

#### Scenario: Revoke is idempotent
- **GIVEN** endpoint `E` was revoked at time `T`
- **WHEN** a client sends `POST /api/v1/endpoints/E/revoke` again
- **THEN** the response status is `200` with `status` `revoked`, `revoked_at` equal to `T` and `updated_at` unchanged

#### Scenario: Revoked endpoint cannot be re-activated
- **GIVEN** endpoint `E` has been revoked
- **WHEN** a client sends `PATCH /api/v1/endpoints/E` with `{"status": "active"}`
- **THEN** the response status is `409` problem+json
- **AND** a subsequent `GET /api/v1/endpoints/E` still shows `status` `revoked`

#### Scenario: Revoked endpoint cannot be renamed
- **GIVEN** endpoint `E` has been revoked
- **WHEN** a client sends `PATCH /api/v1/endpoints/E` with `{"name": "New"}` or `{}`
- **THEN** the response status is `409` problem+json and the endpoint is unchanged

#### Scenario: Concurrent re-enable and revoke
- **GIVEN** a disabled endpoint `E`
- **WHEN** a `PATCH` with `{"status": "active"}` and a revoke are sent concurrently
- **THEN** after both complete, `E` has `status` `revoked`

#### Scenario: Revoke unknown endpoint
- **WHEN** a client sends `POST /api/v1/endpoints/6f1c3a7e-0000-4000-8000-000000000000/revoke` and no such endpoint exists
- **THEN** the response status is `404` problem+json

#### Scenario: Revoke with malformed id
- **WHEN** a client sends `POST /api/v1/endpoints/not-a-uuid/revoke`
- **THEN** the response status is `422` problem+json

### Requirement: Endpoint routes are admin-only
Every endpoint-management route SHALL live under `/api/v1` and therefore require the admin API key
(see the `admin-auth` capability). A request without valid credentials MUST NOT create, change or
reveal any endpoint.

#### Scenario: Unauthenticated create has no effect
- **GIVEN** a project `P` exists
- **WHEN** a client sends `POST /api/v1/projects/P/endpoints` with a valid body and a wrong key
- **THEN** the response status is `401`
- **AND** a subsequent authenticated `GET /api/v1/projects/P/endpoints` returns no items

#### Scenario: Unauthenticated revoke has no effect
- **GIVEN** an active endpoint `E`
- **WHEN** a client sends `POST /api/v1/endpoints/E/revoke` without an `Authorization` header
- **THEN** the response status is `401` and `E` is still `active`

