## ADDED Requirements

### Requirement: OpenAPI publishes the problem detail schemas
The OpenAPI document served at `/openapi.json` SHALL define, under `components.schemas`, a
`ProblemDetail` schema with the members `type`, `title`, `status`, `detail` and `instance`, all
listed as required, and a `ValidationProblemDetail` schema with the same members plus a required `errors`
array whose items (`FieldError`) have the required members `loc` (array of strings or integers) and
`msg` (string). Each schema MUST match the bodies the API actually sends for that kind of error. The
document MUST NOT contain FastAPI's default `HTTPValidationError` or `ValidationError` schemas, and
no operation MAY reference them.

#### Scenario: Problem schemas are published
- **WHEN** a client fetches `/openapi.json`
- **THEN** `components.schemas` contains `ProblemDetail`, `ValidationProblemDetail` and `FieldError`
- **AND** `ProblemDetail.required` contains `type`, `title`, `status`, `detail` and `instance`
- **AND** `ValidationProblemDetail.required` contains `errors`

#### Scenario: Default validation schema is gone
- **WHEN** a client fetches `/openapi.json`
- **THEN** `components.schemas` contains neither `HTTPValidationError` nor `ValidationError`

#### Scenario: Error bodies match the declared schema
- **GIVEN** a `401`, a `404`, a `409` and a `422` response obtained from real admin API calls
- **WHEN** each body is validated against the schema the operation declares for that status
- **THEN** every body is valid
- **AND** no body contains a member that the schema does not define

### Requirement: Error responses are declared as problem+json
The OpenAPI document SHALL declare every `4xx` or `5xx` response of every operation with exactly
one content type, `application/problem+json`, whose schema references
`ProblemDetail` or, for `422`, `ValidationProblemDetail`. Error responses MUST NOT be declared under
`application/json`.

#### Scenario: No error response under application/json
- **WHEN** a test walks every operation of `/openapi.json`
- **THEN** every response whose status starts with `4` or `5` has `content` with the single key `application/problem+json`

#### Scenario: Health 503 is problem+json
- **WHEN** a client fetches `/openapi.json`
- **THEN** `GET /health` declares `503` under `application/problem+json` with the `ProblemDetail` schema

### Requirement: Every operation declares the errors it can return
Each operation in the OpenAPI document SHALL declare every error status it can actually return,
and MUST NOT declare a `4xx` status it can never return. In particular:

- every operation that requires the admin API key (all of `/api/v1` and `GET /metrics`) MUST
  declare `401`;
- every operation with a resource id in its path (a path parameter whose name ends in `_id`) MUST
  declare `404`;
- `PATCH /api/v1/endpoints/{endpoint_id}`, `PUT` and `DELETE /api/v1/endpoints/{endpoint_id}/destinations/{destination_id}`,
  `POST /api/v1/events/{event_id}/replay` and `POST /api/v1/deliveries/{delivery_id}/cancel` MUST
  declare `409`;
- every operation that accepts path, query or body input that can fail validation MUST declare
  `422` with `ValidationProblemDetail`;
- `POST /ingest/{token}` MUST declare `401`, `404`, `405` and `413` and MUST NOT declare `422`;
- `GET /health` MUST declare `503`;
- every operation MUST declare `500`.

#### Scenario: Protected operations declare 401
- **GIVEN** the operations of `/openapi.json` that carry the `AdminApiKey` security requirement (taken from the document, not hard-coded)
- **WHEN** a test inspects their `responses`
- **THEN** each of them declares `401`

#### Scenario: Operations with a path id declare 404
- **GIVEN** the operations of `/openapi.json` with a path parameter whose name ends in `_id` (taken from the document, not hard-coded)
- **WHEN** a test inspects their `responses`
- **THEN** each of them declares `404`

#### Scenario: Conflicting operations declare 409
- **WHEN** a client fetches `/openapi.json`
- **THEN** `PATCH /api/v1/endpoints/{endpoint_id}`, `PUT /api/v1/endpoints/{endpoint_id}/destinations/{destination_id}`, `DELETE /api/v1/endpoints/{endpoint_id}/destinations/{destination_id}`, `POST /api/v1/events/{event_id}/replay` and `POST /api/v1/deliveries/{delivery_id}/cancel` each declare `409`

#### Scenario: Input operations declare the real 422
- **WHEN** a client fetches `/openapi.json`
- **THEN** every `/api/v1` operation declares `422` referencing `ValidationProblemDetail`

#### Scenario: Ingest declares only reachable errors
- **WHEN** a client fetches `/openapi.json`
- **THEN** `POST /ingest/{token}` declares `401`, `404`, `405`, `413` and `500`
- **AND** it does not declare `422`

#### Scenario: Public operations do not declare 401
- **WHEN** a client fetches `/openapi.json`
- **THEN** `GET /health` does not declare `401`

### Requirement: Real error responses conform to the declared contract
The API SHALL return, for the statuses declared in the OpenAPI document, bodies that validate
against the declared schemas, with media type `application/problem+json`. A rejected admin API key
MUST also carry `WWW-Authenticate: Bearer`; a rejected ingest signature MUST NOT carry a
`WWW-Authenticate` header. No error body MAY contain the admin API key, an ingest token or a
submitted secret value.

#### Scenario: Real 401 matches ProblemDetail
- **WHEN** a client sends `GET /api/v1/projects` without an `Authorization` header
- **THEN** the response status is `401` with `Content-Type: application/problem+json` and `WWW-Authenticate: Bearer`
- **AND** the body validates against `ProblemDetail` with `detail` `Missing or invalid admin API key.`

#### Scenario: Real 404 matches ProblemDetail
- **GIVEN** a valid admin API key
- **WHEN** a client sends `GET /api/v1/projects/{project_id}` for an id that does not exist
- **THEN** the response status is `404` with `Content-Type: application/problem+json`
- **AND** the body validates against `ProblemDetail` with `detail` `Project not found.` and `instance` equal to the request path

#### Scenario: Real 409 matches ProblemDetail
- **GIVEN** a valid admin API key and a revoked ingest endpoint
- **WHEN** a client sends `PATCH /api/v1/endpoints/{endpoint_id}` for it
- **THEN** the response status is `409` with `Content-Type: application/problem+json`
- **AND** the body validates against `ProblemDetail` with `title` `Conflict`

#### Scenario: Real 422 matches ValidationProblemDetail
- **GIVEN** a valid admin API key
- **WHEN** a client sends `GET /api/v1/projects?limit=0`
- **THEN** the response status is `422` with `Content-Type: application/problem+json`
- **AND** the body validates against `ValidationProblemDetail` and `errors` contains an item whose `loc` is `["query", "limit"]`

#### Scenario: Real 422 does not echo a submitted secret
- **GIVEN** a valid admin API key
- **WHEN** a client sends `GET /api/v1/projects?cursor=s3cr3t-cursor-value`
- **THEN** the response status is `422` and validates against `ValidationProblemDetail`
- **AND** the body does not contain `s3cr3t-cursor-value`

#### Scenario: Ingest signature failure has no WWW-Authenticate
- **GIVEN** an active ingest endpoint with a signature secret
- **WHEN** a client posts to its ingest URL with an invalid signature
- **THEN** the response status is `401` and the body validates against `ProblemDetail`
- **AND** the response has no `WWW-Authenticate` header and `instance` is `/ingest/[REDACTED]`

### Requirement: Every 422 carries an errors array
Every `422` response body SHALL include a non-empty `errors` array of `{loc, msg}` items, including
the `422` returned when an endpoint and a destination belong to different projects, whose `errors`
MUST contain one item with `loc` `["path", "destination_id"]`. The `detail` and status of that
response are unchanged.

#### Scenario: Cross-project link 422 has errors
- **GIVEN** a valid admin API key, an endpoint of project A and a destination of project B
- **WHEN** a client sends `PUT /api/v1/endpoints/{endpoint_id}/destinations/{destination_id}`
- **THEN** the response status is `422` with `detail` `Endpoint and destination belong to different projects.`
- **AND** the body validates against `ValidationProblemDetail` and `errors` contains an item whose `loc` is `["path", "destination_id"]`
