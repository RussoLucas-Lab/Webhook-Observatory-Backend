# error-responses Specification

## Purpose
The single error format of the API (RFC 9457 problem details) and what errors must never expose.
## Requirements
### Requirement: Errors use RFC 9457 problem details
Every error response produced by the API (status `4xx` or `5xx`) SHALL use media type
`application/problem+json` and a JSON object with the members `type`, `title`, `status`, `detail`
and `instance`. `type` MUST be `about:blank` unless a more specific problem type is defined,
`title` MUST be the standard HTTP reason phrase for `status`, `status` MUST equal the HTTP status
code of the response, and `instance` MUST be the request path.

#### Scenario: Unknown route
- **WHEN** a client sends `GET /does-not-exist`
- **THEN** the response status is `404`
- **AND** the `Content-Type` is `application/problem+json`
- **AND** the body is `{"type": "about:blank", "title": "Not Found", "status": 404, "detail": <string>, "instance": "/does-not-exist"}`

#### Scenario: Method not allowed
- **WHEN** a client sends `POST /health`
- **THEN** the response status is `405`
- **AND** the `Content-Type` is `application/problem+json`
- **AND** the body has `status` `405` and `title` `Method Not Allowed`
- **AND** the response keeps the `Allow` header listing the permitted methods

#### Scenario: Errors raised deliberately by application code
- **GIVEN** a route that raises an HTTP error with status `409` and a detail message
- **WHEN** a client calls that route
- **THEN** the response status is `409` with a problem+json body whose `title` is `Conflict` and whose `detail` is that message

### Requirement: Validation errors list the offending fields
When a request fails input validation (path, query, header or body), the API SHALL respond with
`422` problem+json whose `detail` is a generic sentence and which adds an `errors` array. Each item
MUST contain `loc` (list of path segments) and `msg` (human-readable message). The response MUST NOT
echo the submitted input values.

#### Scenario: Invalid body field
- **GIVEN** a route that expects a JSON body with an integer field `count`
- **WHEN** a client sends `{"count": "not-a-number"}`
- **THEN** the response status is `422`
- **AND** the `Content-Type` is `application/problem+json`
- **AND** `errors` contains an item whose `loc` ends with `"count"` and has a non-empty `msg`

#### Scenario: Submitted values are not echoed
- **GIVEN** a route that expects a JSON body with an integer field `count`
- **WHEN** a client sends `{"count": "s3cr3t-value"}`
- **THEN** the `422` response body does not contain the string `s3cr3t-value`

#### Scenario: Malformed JSON
- **GIVEN** a route that expects a JSON body
- **WHEN** a client sends a body that is not valid JSON with `Content-Type: application/json`
- **THEN** the response status is `422` with a problem+json body containing an `errors` array

### Requirement: Unexpected failures do not leak internals
If an unhandled exception occurs while processing a request, the API SHALL return `500`
problem+json with `title` `Internal Server Error` and a generic `detail`. The response MUST NOT
contain the exception message, exception type or a stack trace. The exception SHALL be logged
server-side.

#### Scenario: Unhandled exception
- **GIVEN** a route that raises an unexpected exception with message `boom-internal-detail`
- **WHEN** a client calls that route
- **THEN** the response status is `500`
- **AND** the `Content-Type` is `application/problem+json`
- **AND** the body does not contain `boom-internal-detail`, the exception class name, or `Traceback`
- **AND** an error log record is emitted for the exception

