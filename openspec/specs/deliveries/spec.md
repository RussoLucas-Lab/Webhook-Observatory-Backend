# deliveries Specification

## Purpose
TBD - created by archiving change deliver-events. Update Purpose after archive.
## Requirements
### Requirement: Delivery representation
A delivery SHALL be represented as a JSON object with exactly the members `id` (UUID), `event_id`
(UUID), `destination_id` (UUID), `status` (one of `pending`, `processing`, `retry_scheduled`,
`succeeded`, `dead_letter`, `cancelled`), `attempt_count` (integer), `max_attempts` (integer),
`next_attempt_at` (ISO 8601 timestamp with UTC offset), `lease_expires_at` (timestamp or `null`),
`last_error_code` (string or `null`), `dead_letter_reason` (string or `null`), `is_replay`
(boolean), `created_at`, `updated_at` (timestamps) and `completed_at` (timestamp or `null`).
`max_attempts` MUST be the destination's `max_attempts` at the time the delivery was created and
MUST NOT change when the destination is later updated.

#### Scenario: New delivery shape
- **GIVEN** an active endpoint linked to an active destination `D` with `max_attempts` `3`, and the worker is not running
- **WHEN** a webhook is accepted for the endpoint and a client sends `GET /api/v1/deliveries/{id}` for the created delivery
- **THEN** the response status is `200` with exactly the members listed above
- **AND** `status` is `pending`, `attempt_count` is `0`, `max_attempts` is `3`, `is_replay` is `false`, and `lease_expires_at`, `last_error_code`, `dead_letter_reason` and `completed_at` are `null`

#### Scenario: Snapshot of max attempts
- **GIVEN** a `pending` delivery to destination `D` created while `D` had `max_attempts` `3`
- **WHEN** `D` is updated to `max_attempts` `7`
- **THEN** the delivery's `max_attempts` is still `3`

### Requirement: Get a delivery by id
`GET /api/v1/deliveries/{delivery_id}` SHALL return `200` with the delivery. A well-formed UUID that
matches no delivery MUST return `404` problem+json; a malformed id MUST return `422` problem+json.

#### Scenario: Unknown delivery
- **WHEN** a client sends `GET /api/v1/deliveries/6f1c3a7e-0000-4000-8000-000000000000` and no such delivery exists
- **THEN** the response status is `404` problem+json

#### Scenario: Malformed delivery id
- **WHEN** a client sends `GET /api/v1/deliveries/not-a-uuid`
- **THEN** the response status is `422` problem+json with an `errors` item whose `loc` ends with `"delivery_id"`

### Requirement: List deliveries
`GET /api/v1/deliveries` SHALL return a cursor-paginated page (`items`, `next_cursor`) of deliveries
ordered newest first by `created_at`, ties broken by `id`. It SHALL accept the optional filters
`event_id` (UUID), `destination_id` (UUID) and `status` (one of the delivery statuses), combined with
AND. A filter id that matches nothing MUST give an empty page, not `404`. A malformed UUID filter or
an unknown `status` value MUST return `422` problem+json with `errors[].loc` pointing at the query
parameter. `limit` and `cursor` follow the shared pagination rules (default 50, 1–200).

#### Scenario: Filter by event
- **GIVEN** event `E1` with deliveries to destinations `D1` and `D2`, and event `E2` with one delivery to `D1`
- **WHEN** a client sends `GET /api/v1/deliveries?event_id=E1`
- **THEN** the response contains exactly the two deliveries of `E1`

#### Scenario: Filter by destination and status
- **GIVEN** destination `D1` has one `succeeded` and one `dead_letter` delivery, and `D2` has one `succeeded` delivery
- **WHEN** a client sends `GET /api/v1/deliveries?destination_id=D1&status=succeeded`
- **THEN** the response contains exactly the `succeeded` delivery of `D1`

#### Scenario: Newest first and pagination
- **GIVEN** five deliveries
- **WHEN** a client walks `GET /api/v1/deliveries?limit=2` following `next_cursor`
- **THEN** it receives pages of 2, 2 and 1 deliveries, newest first, each delivery exactly once, and the last page has `next_cursor` `null`

#### Scenario: Unknown filter id
- **WHEN** a client sends `GET /api/v1/deliveries?event_id=6f1c3a7e-0000-4000-8000-000000000000`
- **THEN** the response status is `200` with an empty `items` list

#### Scenario: Invalid status filter
- **WHEN** a client sends `GET /api/v1/deliveries?status=done`
- **THEN** the response status is `422` problem+json with an `errors` item whose `loc` is `["query", "status"]`

#### Scenario: Malformed filter id
- **WHEN** a client sends `GET /api/v1/deliveries?destination_id=not-a-uuid`
- **THEN** the response status is `422` problem+json with an `errors` item whose `loc` is `["query", "destination_id"]`

### Requirement: List the attempts of a delivery
`GET /api/v1/deliveries/{delivery_id}/attempts` SHALL return `200` with a JSON object whose only
member is `items`: every attempt of the delivery ordered by `attempt_number` ascending (the list is
not paginated). An attempt SHALL be represented with exactly the members `id` (UUID), `delivery_id`
(UUID), `attempt_number` (integer starting at 1), `outcome` (one of `in_progress`, `success`,
`retryable_error`, `permanent_error`, `abandoned`), `http_status` (integer or `null`), `error_code`
(string or `null`), `error_message` (string or `null`), `response_excerpt` (string or `null`),
`started_at` (timestamp), `finished_at` (timestamp or `null`) and `duration_ms` (integer or `null`).
An unknown delivery MUST return `404` problem+json; a malformed id `422` problem+json.

#### Scenario: Attempts of a delivered webhook
- **GIVEN** a delivery that the worker sent once and that succeeded with `200`
- **WHEN** a client sends `GET /api/v1/deliveries/{id}/attempts`
- **THEN** the response status is `200` with one item having exactly the members listed above, `attempt_number` `1`, `outcome` `success` and `http_status` `200`

#### Scenario: Delivery not yet attempted
- **GIVEN** a `pending` delivery that no worker has claimed
- **WHEN** a client sends `GET /api/v1/deliveries/{id}/attempts`
- **THEN** the response status is `200` with `items` `[]`

#### Scenario: Attempts of an unknown delivery
- **WHEN** a client sends `GET /api/v1/deliveries/6f1c3a7e-0000-4000-8000-000000000000/attempts` and no such delivery exists
- **THEN** the response status is `404` problem+json

### Requirement: Delivery data never exposes destination secrets
No delivery or attempt response SHALL contain the destination's auth header value, the destination
URL, or the request headers sent to the destination.

#### Scenario: Auth header value not exposed
- **GIVEN** a destination with auth header `Authorization: Bearer dest-secret-123` and a delivery to it that the worker has attempted
- **WHEN** a client reads the delivery, the delivery list and the delivery's attempts
- **THEN** none of the response bodies contains `dest-secret-123`

### Requirement: Delivery routes are admin-only
Every route under `/api/v1/deliveries` SHALL require the admin API key; without a valid key it MUST
return `401` problem+json and no data.

#### Scenario: Unauthenticated list
- **WHEN** a client sends `GET /api/v1/deliveries` without an `Authorization` header
- **THEN** the response status is `401` problem+json with `WWW-Authenticate: Bearer`

