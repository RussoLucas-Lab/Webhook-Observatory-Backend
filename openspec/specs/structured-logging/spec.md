# structured-logging Specification

## Purpose
The shape of log output from the `api` and `worker` processes: one JSON object per line on standard output, fixed base fields, stable event names, and the rule that secrets and bodies never appear in a log record.
## Requirements
### Requirement: Log records are JSON lines on standard output
The API process and the worker process SHALL write every log record to standard output as exactly
one line that is one JSON object. A record MUST NOT span several lines: line breaks inside a value
(for example in a stack trace) MUST be escaped inside the JSON string. Each record MUST be written
once, not repeated in a second format or on a second stream. This applies from the moment the
process has loaded its settings; the error printed when settings cannot be loaded is outside this
requirement.

#### Scenario: API record is one JSON object per line
- **GIVEN** the API is running with `LOG_LEVEL=INFO`
- **WHEN** a sender sends an accepted `POST /ingest/T`
- **THEN** every line the API wrote to standard output for that request parses as a JSON object
- **AND** no log line was written to standard error

#### Scenario: Worker record is one JSON object per line
- **GIVEN** valid settings
- **WHEN** the worker is started and then stopped
- **THEN** every line it wrote to standard output parses as a JSON object
- **AND** one of them has `message` `worker.started` and a later one has `message` `worker.stopping`

#### Scenario: Multi-line content stays on one line
- **GIVEN** a route that raises an unexpected exception
- **WHEN** a client calls that route
- **THEN** the record written for the exception is a single line that parses as a JSON object

#### Scenario: Each record is written once
- **GIVEN** the API is served by its HTTP server with `LOG_LEVEL=INFO`
- **WHEN** a client sends `GET /health`
- **THEN** exactly one access record for that request is written

### Requirement: Every record carries the base fields
Every log record SHALL contain the members `timestamp`, `level`, `service`, `logger` and `message`.
`timestamp` MUST be the time the record was created, in UTC, as ISO 8601 with millisecond precision
and a `Z` suffix (for example `2026-01-15T12:30:00.123Z`). `level` MUST be one of `DEBUG`, `INFO`,
`WARNING`, `ERROR`, `CRITICAL`. `service` MUST be `api` in the API process and `worker` in the
worker process. `logger` MUST be the name of the logger that emitted the record. `message` MUST be
a string.

#### Scenario: Base fields in the API
- **GIVEN** the API is running
- **WHEN** it writes any log record
- **THEN** the record has `timestamp`, `level`, `service`, `logger` and `message`
- **AND** `service` is `api`
- **AND** `timestamp` matches `YYYY-MM-DDTHH:MM:SS.mmmZ`

#### Scenario: Base fields in the worker
- **GIVEN** the worker is running
- **WHEN** it writes any log record
- **THEN** the record has `timestamp`, `level`, `service`, `logger` and `message`
- **AND** `service` is `worker`

#### Scenario: Timestamp is UTC whatever the local time zone
- **GIVEN** the process runs with a local time zone other than UTC
- **WHEN** a record is created at 12:30:00.123 UTC
- **THEN** its `timestamp` is that instant with the `Z` suffix, not the local time

### Requirement: Application events are named and carry values as members
A record emitted by the application's own code SHALL use a stable event name as its `message`
(lower-case words separated by dots, for example `delivery.retry_scheduled`) with no values
interpolated into it. The values of the event MUST be written as separate members of the JSON
object. Only members from this fixed set MUST ever be written, besides the base fields:
`request_id`, `endpoint_id`, `event_id`, `delivery_id`, `attempt_number`, `destination_id`,
`status`, `http_status`, `duration_ms`, `error_code`, `reason`, `error_type`, `delay_seconds`,
`method`, `route`, `poll_interval_seconds`, `batch_size`, `deleted_count` and `exception`. A value
attached to a record under any other name MUST NOT be written. A member without a value MUST be
omitted, not written as `null`. Ids MUST be written as strings; counts, status codes and durations
as JSON numbers.

#### Scenario: Values are members, not message text
- **GIVEN** a delivery `L` whose first attempt gets a `503` from its destination
- **WHEN** the worker schedules the retry
- **THEN** one record has `message` exactly `delivery.retry_scheduled`
- **AND** it has `delivery_id` equal to `L` as a string, `attempt_number` `1` as a number, `error_code` and `delay_seconds` as members

#### Scenario: Unknown member is dropped
- **GIVEN** application code attaches the values `event_id` `V` and `body` `payload-marker-555` to a record
- **WHEN** the record is written
- **THEN** the line has `event_id` `V`
- **AND** the line has no member `body` and does not contain `payload-marker-555`

#### Scenario: Missing values are omitted
- **GIVEN** the worker is running and no delivery is being processed
- **WHEN** it writes `worker.claim_failed`
- **THEN** the record has no `delivery_id`, `event_id`, `attempt_number` or `request_id` member

#### Scenario: A value that is not a JSON type is still written
- **GIVEN** application code attaches a UUID object as `endpoint_id`
- **WHEN** the record is written
- **THEN** the line parses as JSON and `endpoint_id` is the UUID in its canonical string form

#### Scenario: Deleted count is a number
- **GIVEN** a retention sweep that deleted `3` events
- **WHEN** it writes `retention.completed`
- **THEN** the record has `deleted_count` `3` as a JSON number

### Requirement: The log level is controlled by LOG_LEVEL
Records below the level set by `LOG_LEVEL` SHALL NOT be written, in the API and in the worker.
Whatever `LOG_LEVEL` is, records of the outbound HTTP client library below `WARNING` MUST NOT be
written, in either process, because they contain request URLs.

#### Scenario: Records below the threshold are not written
- **GIVEN** the API is running with `LOG_LEVEL=WARNING`
- **WHEN** a sender sends an accepted `POST /ingest/T`
- **THEN** no record with `message` `ingest.accepted` is written

#### Scenario: Records at the threshold are written
- **GIVEN** the API is running with `LOG_LEVEL=INFO`
- **WHEN** a sender sends an accepted `POST /ingest/T`
- **THEN** one record with `message` `ingest.accepted` and `level` `INFO` is written

#### Scenario: HTTP client debug records are suppressed
- **GIVEN** the worker is running with `LOG_LEVEL=DEBUG` and a destination `https://hooks.example.com/t/url-token-777`
- **WHEN** the worker attempts a delivery to it
- **THEN** no written record contains `url-token-777`

### Requirement: HTTP server records use the same format
The API process SHALL write the records emitted by the HTTP server that serves it (start-up and
shutdown, server errors and the access log) in the same JSON format with the same base fields, through the
same output. The access record of an ingest request MUST keep showing the path as
`/ingest/[REDACTED]` without its query string, as required by the `event-capture` capability.

#### Scenario: Access record is JSON
- **GIVEN** the API is served by its HTTP server with `LOG_LEVEL=INFO`
- **WHEN** a client sends `GET /health`
- **THEN** one written record has `logger` `uvicorn.access`, `service` `api` and a `message` containing `GET /health`

#### Scenario: Access record of an ingest request stays redacted
- **GIVEN** the API is served by its HTTP server and an active endpoint with token `T`
- **WHEN** a sender sends `POST /ingest/T?api_key=q-secret`
- **THEN** the written access record's `message` contains `/ingest/[REDACTED]`
- **AND** no written line contains `T` or `q-secret`

#### Scenario: Server start-up record is JSON
- **WHEN** the API's HTTP server finishes starting
- **THEN** its start-up records parse as JSON objects with `service` `api`

### Requirement: Unexpected exceptions are logged as one structured record
When an unhandled exception occurs while a request is processed, the API SHALL write one record
with `level` `ERROR`, `message` `request.unhandled_error`, `method` (the HTTP method), `route` (the
matched route template, or `<unmatched>`; never the real path) and `exception` (the exception type
and stack trace as one string). When the worker's own code fails while sending a delivery, it SHALL
write one record with `level` `ERROR`, `message` `delivery.send_failed` and `error_type` (the
exception's class name), and MUST NOT write the exception's text or stack trace. Neither failure
may stop the process.

#### Scenario: Unhandled exception in a request
- **GIVEN** a route `/test/boom/{item}` that raises an unexpected exception
- **WHEN** a client sends `GET /test/boom/path-token`
- **THEN** the response is `500` problem+json as defined by the `error-responses` capability
- **AND** one record has `level` `ERROR`, `message` `request.unhandled_error`, `method` `GET`, `route` `/test/boom/{item}` and an `exception` member naming the exception type
- **AND** no member of that record contains `path-token`

#### Scenario: Unhandled exception on the ingest route does not log the token
- **GIVEN** an active endpoint with token `T` and a failure while its event is stored
- **WHEN** a sender sends `POST /ingest/T`
- **THEN** the `request.unhandled_error` record has `route` `/ingest/{token}`
- **AND** no written line contains `T`

#### Scenario: Worker bug while sending
- **GIVEN** the worker claimed delivery `L` and its sending code raises an unexpected exception with message `boom-internal-detail`
- **WHEN** the attempt is processed
- **THEN** one record has `level` `ERROR`, `message` `delivery.send_failed`, `delivery_id` `L` and `error_type` set to the exception's class name
- **AND** no written line contains `boom-internal-detail`
- **AND** the worker keeps running

### Requirement: Log lines never contain secrets or payloads
No log line written by the API or the worker, at any level including `DEBUG`, SHALL contain: an
ingest token; the admin API key; a signature secret or a signature value; a destination URL, a destination
auth header value or any other destination credential; the value of an `Authorization` or
`Cookie` header; the provider's event id; a query string of an ingest request; or any part of a
request or response body. Records MUST identify what they are about by ids (`request_id`,
`endpoint_id`, `event_id`, `delivery_id`, `destination_id`), numbers and normalised codes
(`reason`, `error_code`, `status`, `error_type`) only. In the access record of any request, every
value of an `external_event_id` query parameter (the admin API's event filter) MUST be shown as
`[REDACTED]`, also when the parameter name is percent-encoded; the rest of the query is unchanged.

#### Scenario: Admin API traffic leaves no secret in the output
- **GIVEN** the written log output is captured with `LOG_LEVEL=DEBUG`
- **WHEN** a client calls `GET /api/v1/projects` once with the valid admin key and once with the wrong key `wrong-key-0123456789`
- **AND** creates a destination with URL `https://hooks.example.com/t/url-token-777` and auth header value `dest-secret-123`
- **AND** creates an endpoint with signature secret `whsec-s3cr3t-value`
- **THEN** no written line contains the valid admin key, `wrong-key-0123456789`, `url-token-777`, `dest-secret-123`, `whsec-s3cr3t-value` or the endpoint's token

#### Scenario: Ingest traffic leaves no secret or payload in the output
- **GIVEN** the written log output is captured with `LOG_LEVEL=DEBUG`, including the access log
- **AND** an active endpoint with token `T`, a signature secret and `event_id_header` `X-Event-Id`
- **WHEN** a sender sends `POST /ingest/T?api_key=q-secret` with headers `Authorization: Bearer abc123`, `Cookie: session=c00kie`, `X-Event-Id: evt_secret_1`, a valid signature and body `body-marker-555`, then the same request again, then once more with a wrong signature
- **THEN** no written line contains `T`, `q-secret`, `abc123`, `c00kie`, `evt_secret_1`, `body-marker-555`, the signature secret or either signature value

#### Scenario: Filtering events by provider id leaves no id in the output
- **GIVEN** the written log output is captured with `LOG_LEVEL=DEBUG`, including the access log
- **WHEN** a client calls `GET /api/v1/events?external_event_id=evt_secret_1`, the same with the name written `external%5Fevent%5Fid`, and `GET /api/v1/events?external_event_id=evt_secret_2&limit=2&external_event_id=evt_secret_1`
- **THEN** no written line contains `evt_secret_1` or `evt_secret_2`
- **AND** the access records show `external_event_id=[REDACTED]` (or the encoded name as sent) for each occurrence and keep `limit=2`

#### Scenario: Delivery traffic leaves no secret or payload in the output
- **GIVEN** the written log output is captured with `LOG_LEVEL=DEBUG`
- **AND** a destination `https://hooks.example.com/t/url-token-777` with auth header value `dest-secret-123` and an event with body `body-marker-555`
- **WHEN** the worker attempts deliveries to it that succeed, fail with `500` and a response body `resp-marker-999`, and time out
- **THEN** no written line contains `url-token-777`, `dest-secret-123`, `body-marker-555` or `resp-marker-999`

#### Scenario: Every member name is from the fixed set
- **GIVEN** the written log output of the three scenarios above
- **WHEN** each line written by the application's own loggers is parsed
- **THEN** its member names are all among the base fields and the fixed set of the requirement "Application events are named and carry values as members"

