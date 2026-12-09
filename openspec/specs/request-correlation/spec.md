# request-correlation Specification

## Purpose
How every HTTP request gets an `X-Request-ID` (reused when the client sends a valid one, generated otherwise), and how that id is carried into the log records written while the request is handled.
## Requirements
### Requirement: Every API response carries a request id
The API SHALL assign one request id to every HTTP request and return it in the `X-Request-ID`
response header. This applies to every route and every outcome: successful responses, `GET /health`,
the public ingest route, and every error response (`401`, `404`, `405`, `413`, `422`, `500`, `503`),
including responses for paths that match no route. When the request carries no usable
`X-Request-ID` header (see "A valid client-supplied request id is reused"), the API MUST generate a
new id that is a UUID in its canonical string form, different for every request. The response MUST
contain exactly one `X-Request-ID` header. The request id MUST NOT change the status code or the
body of any response.

#### Scenario: Generated when absent
- **WHEN** a client sends `GET /health` without an `X-Request-ID` header
- **THEN** the response has exactly one `X-Request-ID` header whose value is a UUID

#### Scenario: Different for every request
- **WHEN** a client sends `GET /health` twice without an `X-Request-ID` header
- **THEN** the two responses have different `X-Request-ID` values

#### Scenario: Present on admin API errors
- **WHEN** a client sends `GET /api/v1/projects` without an admin key, `GET /api/v1/projects/{unknown id}` with the key, `POST /api/v1/projects` with an invalid body and the key, and `GET /no/such/route`
- **THEN** the responses are `401`, `404`, `422` and `404` problem+json
- **AND** each has an `X-Request-ID` header

#### Scenario: Present on ingest responses
- **GIVEN** an active endpoint with token `T` and `MAX_INGEST_BODY_BYTES` `1024`
- **WHEN** a sender sends an accepted `POST /ingest/T`, `POST /ingest/unknown-token-xyz`, `GET /ingest/T` and `POST /ingest/T` with a 2048-byte body
- **THEN** the responses are `202`, `404`, `405` and `413`
- **AND** each has an `X-Request-ID` header
- **AND** no `X-Request-ID` value contains `T`

#### Scenario: Present on an unexpected failure
- **GIVEN** a route that raises an unexpected exception
- **WHEN** a client calls that route
- **THEN** the response is `500` problem+json with an `X-Request-ID` header

#### Scenario: Present when the database is down
- **GIVEN** the database cannot be reached
- **WHEN** a client sends `GET /health`
- **THEN** the response is `503` problem+json with an `X-Request-ID` header

#### Scenario: Error bodies are unchanged
- **GIVEN** an endpoint with token `T` that is `disabled` and another with token `U` that is `revoked`
- **WHEN** a sender sends `POST /ingest/T`, `POST /ingest/U` and `POST /ingest/unknown-token-xyz`
- **THEN** the three `404` responses still have the same `Content-Type` and byte-identical bodies
- **AND** no problem+json body contains a request id member

### Requirement: A valid client-supplied request id is reused
The API SHALL use a client-supplied value as the request id, unchanged, when the request carries
exactly one `X-Request-ID` header whose value is 1 to 64 characters long and consists only of ASCII
letters, digits, `.`, `_` and `-`. The header name MUST be matched case-insensitively. Any other value (empty,
longer than 64 characters, containing any other character) and a repeated `X-Request-ID` header
MUST be ignored: the API MUST NOT reject the request because of it, MUST generate a new id instead,
and the ignored value MUST NOT appear in the response headers or in any log record.

#### Scenario: Valid id is echoed
- **WHEN** a client sends `GET /health` with `X-Request-ID: req_42.a-B`
- **THEN** the response has `X-Request-ID: req_42.a-B`

#### Scenario: Header name in another case
- **WHEN** a client sends `GET /health` with `x-request-id: req_42`
- **THEN** the response has `X-Request-ID: req_42`

#### Scenario: Longest accepted id
- **WHEN** a client sends `GET /health` with an `X-Request-ID` of 64 letters
- **THEN** the response echoes that value

#### Scenario: Too long
- **WHEN** a client sends `GET /health` with an `X-Request-ID` of 65 letters
- **THEN** the response status is `200`
- **AND** its `X-Request-ID` is a generated UUID, not the value sent

#### Scenario: Forbidden characters
- **GIVEN** log capture at `DEBUG` level
- **WHEN** a client sends `GET /health` with `X-Request-ID` set to `a b`, `id"x`, `{"a":1}`, `id;drop` or an empty value
- **THEN** each response status is `200` and its `X-Request-ID` is a generated UUID
- **AND** no response header and no captured log record contains the value sent

#### Scenario: Repeated header
- **WHEN** a client sends `GET /health` with two `X-Request-ID` headers, `req_1` and `req_2`
- **THEN** the response status is `200` and its single `X-Request-ID` is a generated UUID

#### Scenario: Sender's request id on the ingest route
- **GIVEN** an active endpoint with token `T`
- **WHEN** a sender sends `POST /ingest/T` with `X-Request-Id: req_42`
- **THEN** the response is `202` with `X-Request-ID: req_42`
- **AND** the stored event's `headers` still contain `x-request-id` `req_42`

### Requirement: The request id is bound to every log record of the request
Every log record the API writes while handling a request SHALL contain the member `request_id`
equal to the `X-Request-ID` of that request's response. This includes records emitted by any layer
of the application (routes, services), the record for an unhandled exception, and the HTTP server's
access record of a request that was answered by the application. Two requests handled concurrently
MUST NOT see each other's id. Records written outside the handling of a request (process start-up
and shutdown) and every record written by the worker MUST NOT have a `request_id` member: the
request id is not stored and is not passed to the worker.

#### Scenario: Application record carries the request id
- **GIVEN** an active endpoint with token `T`
- **WHEN** a sender sends an accepted `POST /ingest/T` with `X-Request-ID: req_42`
- **THEN** the `ingest.accepted` record has `request_id` `req_42`

#### Scenario: Generated id matches the log
- **GIVEN** an active endpoint with token `T`
- **WHEN** a sender sends an accepted `POST /ingest/T` without an `X-Request-ID` header
- **THEN** the `ingest.accepted` record's `request_id` equals the response's `X-Request-ID`

#### Scenario: Access record carries the request id
- **GIVEN** the API is served by its HTTP server with `LOG_LEVEL=INFO`
- **WHEN** a client sends `GET /health` with `X-Request-ID: req_42`
- **THEN** the access record for that request has `request_id` `req_42`

#### Scenario: Unhandled exception record carries the request id
- **GIVEN** a route that raises an unexpected exception
- **WHEN** a client calls that route with `X-Request-ID: req_42`
- **THEN** the `request.unhandled_error` record has `request_id` `req_42`
- **AND** the `500` response has `X-Request-ID: req_42`

#### Scenario: Concurrent requests do not mix ids
- **GIVEN** an active endpoint with token `T`
- **WHEN** twenty accepted `POST /ingest/T` requests are sent at the same time, each with its own `X-Request-ID`
- **THEN** each response's `event_id` appears in exactly one `ingest.accepted` record
- **AND** that record's `request_id` equals the `X-Request-ID` of the response carrying that `event_id`

#### Scenario: No request id after the request
- **WHEN** a client sends `GET /health` and, after the response, the process writes a record outside any request
- **THEN** that later record has no `request_id` member

#### Scenario: Worker records have no request id
- **GIVEN** an event accepted by a request with `X-Request-ID: req_42` and linked to a destination that answers `200`
- **WHEN** the worker delivers it
- **THEN** no record written by the worker has a `request_id` member
- **AND** the worker's records and the API's `ingest.accepted` record share the same `event_id`

### Requirement: The request id header is readable by browsers when CORS is enabled
When `CORS_ORIGINS` is not empty, responses to cross-origin requests from an allowed origin SHALL
list `X-Request-ID` in `Access-Control-Expose-Headers`, and a browser MUST be allowed to send an
`X-Request-ID` request header. One exception: the `500` response to an unhandled exception carries no
CORS header at all (it is produced outside the CORS handling), so a browser cannot read it; it MUST
still carry `X-Request-ID`. When `CORS_ORIGINS` is empty the API MUST NOT emit any CORS header,
as required by the `app-configuration` capability, and MUST still return `X-Request-ID`.

#### Scenario: Header exposed to an allowed origin
- **GIVEN** `CORS_ORIGINS=http://localhost:5173`
- **WHEN** a browser sends `GET /health` with `Origin: http://localhost:5173`
- **THEN** the response has an `X-Request-ID` header
- **AND** its `Access-Control-Expose-Headers` contains `X-Request-ID`

#### Scenario: Preflight allows the header and carries an id
- **GIVEN** `CORS_ORIGINS=http://localhost:5173`
- **WHEN** a browser sends a preflight `OPTIONS /api/v1/projects` with `Origin: http://localhost:5173`, `Access-Control-Request-Method: GET` and `Access-Control-Request-Headers: x-request-id`
- **THEN** the response allows the `x-request-id` header
- **AND** the response has an `X-Request-ID` header

#### Scenario: Unexpected failure has no CORS headers
- **GIVEN** `CORS_ORIGINS=http://localhost:5173` and a route that raises an unexpected exception
- **WHEN** a browser calls that route with `Origin: http://localhost:5173`
- **THEN** the response is `500` with an `X-Request-ID` header
- **AND** it has no `Access-Control-Allow-Origin` or `Access-Control-Expose-Headers` header

#### Scenario: No CORS headers when CORS is disabled
- **GIVEN** `CORS_ORIGINS` is empty
- **WHEN** a browser sends `GET /health` with `Origin: http://localhost:5173`
- **THEN** the response has an `X-Request-ID` header and no `Access-Control-Expose-Headers` header

