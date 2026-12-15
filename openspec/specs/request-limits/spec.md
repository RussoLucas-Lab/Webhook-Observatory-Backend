# request-limits Specification

## Purpose
The size limit for request bodies outside ingest, so that no request can exhaust the API's memory, with or without credentials.
## Requirements
### Requirement: Request bodies outside ingest are limited
The API SHALL reject with `413` problem+json any request whose body is larger than
`MAX_REQUEST_BODY_BYTES` bytes (default 65536), on
every route that reads a request body except the ingest route, which has its own limit (see the
`event-capture` capability). The limit MUST hold with and without valid credentials. A rejected request
MUST have no side effects.

#### Scenario: Configured limit
- **GIVEN** `MAX_REQUEST_BODY_BYTES` is `1024` and a valid admin API key
- **WHEN** a client sends `POST /api/v1/projects` with a body of 1025 bytes
- **THEN** the response status is `413` problem+json

#### Scenario: Body over the limit
- **GIVEN** a valid admin API key
- **WHEN** a client sends `POST /api/v1/projects` with a valid JSON body of 65537 bytes and a matching `Content-Length`
- **THEN** the response status is `413` problem+json with `title` `Content Too Large`
- **AND** no project is stored

#### Scenario: Body of exactly the limit
- **GIVEN** a valid admin API key
- **WHEN** a client sends `POST /api/v1/projects` with a valid JSON body of exactly 65536 bytes
- **THEN** the response status is `201`

#### Scenario: Oversized body without credentials
- **WHEN** a client sends `POST /api/v1/projects` with a 30 MB body and no `Authorization` header
- **THEN** the response status is `413` problem+json

#### Scenario: Small body without credentials
- **WHEN** a client sends `POST /api/v1/projects` with `{"name": "x"}` and no `Authorization` header
- **THEN** the response status is `401`

#### Scenario: Ingest keeps its own limit
- **GIVEN** `MAX_INGEST_BODY_BYTES` is `1048576` and an active endpoint with token `T`
- **WHEN** a sender sends `POST /ingest/T` with a 100000-byte body
- **THEN** the response status is `202`

#### Scenario: Route without a body
- **GIVEN** a valid admin API key
- **WHEN** a client sends `GET /api/v1/projects` with a 100000-byte body
- **THEN** the response status is `200`

### Requirement: An oversized body is never held in memory
When `Content-Length` declares more than the limit, the request SHALL be rejected before the body is
read. When the length is not declared, the limit MUST be enforced by counting bytes as they arrive, and
reading MUST stop as soon as it is exceeded.

#### Scenario: Declared length over the limit
- **WHEN** a client sends the headers of `POST /api/v1/projects` with `Content-Length: 31457280` and no `Authorization` header
- **THEN** the response status is `413` problem+json without waiting for the body

#### Scenario: Chunked body over the limit
- **GIVEN** a valid admin API key
- **WHEN** a client sends `POST /api/v1/projects` with `Transfer-Encoding: chunked`, no `Content-Length` and 131072 bytes
- **THEN** the response status is `413` problem+json
- **AND** no project is stored

### Requirement: The size rejection is readable and documented
The `413` response SHALL carry `X-Request-ID` and, for an allowed cross-origin request, the CORS
headers, and MUST NOT contain any part of the submitted body. In the OpenAPI document every operation
with a request body MUST declare `413` with the `ProblemDetail` schema, and an operation without a
request body MUST NOT declare it, except the ingest route, which reads the raw body and declares its
own `413`.

#### Scenario: Browser can read the rejection
- **GIVEN** `CORS_ORIGINS=http://localhost:5173`
- **WHEN** a browser sends an oversized `POST /api/v1/projects` with `Origin: http://localhost:5173`
- **THEN** the `413` response has `Access-Control-Allow-Origin: http://localhost:5173` and an `X-Request-ID` header

#### Scenario: Submitted content is not echoed
- **WHEN** a client sends an oversized body that contains `s3cr3t-value`
- **THEN** the `413` response does not contain `s3cr3t-value`

#### Scenario: Declared in OpenAPI
- **WHEN** a test walks every operation of `/openapi.json`
- **THEN** every operation other than `POST /ingest/{token}` declares `413` if and only if it has a `requestBody`
- **AND** `POST /ingest/{token}` declares `413`

