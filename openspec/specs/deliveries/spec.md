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

### Requirement: Cancel a delivery
`POST /api/v1/deliveries/{delivery_id}/cancel` (no request body) SHALL cancel a delivery that is
waiting to be attempted. When the delivery is `pending` or `retry_scheduled` (whether or not it is
due, and whether its destination is `active` or `disabled`) it MUST become `cancelled` with
`completed_at` set, and the response MUST be `200` with the delivery representation. A `cancelled`
delivery MUST never be attempted again; its `attempt_count`, `last_error_code` and attempts MUST
be kept as they were. Cancelling a delivery that is already `cancelled` MUST return `200` with the
delivery unchanged. A delivery that is `processing`, `succeeded` or `dead_letter` MUST NOT be
changed: the response MUST be `409` problem+json whose `detail` names the delivery's current
status. A well-formed UUID that matches no delivery MUST return `404` problem+json; a malformed id
MUST return `422` problem+json. When a cancel request and a worker's claim race for the same
delivery, exactly one MUST win: either the delivery is `cancelled` and no request is sent, or the
attempt proceeds and the cancel request gets `409`.

#### Scenario: Cancel a pending delivery
- **GIVEN** a `pending` delivery `L` that no worker has claimed
- **WHEN** a client sends `POST /api/v1/deliveries/L/cancel`
- **THEN** the response status is `200` with the delivery representation, `status` `cancelled`, `completed_at` set, `attempt_count` `0`, `lease_expires_at` `null` and `dead_letter_reason` `null`
- **AND** `GET /api/v1/deliveries/L` returns the same delivery

#### Scenario: Cancel a scheduled retry
- **GIVEN** a `retry_scheduled` delivery `L` with `attempt_count` `2` and `last_error_code` `http_503`
- **WHEN** a client sends `POST /api/v1/deliveries/L/cancel`
- **THEN** the response status is `200` with `status` `cancelled`, `attempt_count` `2` and `last_error_code` `http_503`
- **AND** `GET /api/v1/deliveries/L/attempts` still returns its two attempts

#### Scenario: Cancelled delivery is never sent
- **GIVEN** a `retry_scheduled` delivery that was cancelled before its `next_attempt_at`
- **WHEN** `next_attempt_at` passes and the worker runs iterations
- **THEN** no request is sent to the destination and the delivery stays `cancelled` with no new attempt

#### Scenario: Cancel a paused delivery of a disabled destination
- **GIVEN** a `pending` delivery whose destination is `disabled`
- **WHEN** a client sends `POST /api/v1/deliveries/{id}/cancel`
- **THEN** the response status is `200` with `status` `cancelled`
- **AND** re-enabling the destination does not cause the delivery to be sent

#### Scenario: Cancel twice
- **GIVEN** a delivery `L` that was cancelled
- **WHEN** a client sends `POST /api/v1/deliveries/L/cancel` again
- **THEN** the response status is `200` with `status` `cancelled` and the same `completed_at` and `updated_at` as after the first cancel

#### Scenario: Delivery in flight cannot be cancelled
- **GIVEN** a `processing` delivery `L` with an attempt in flight
- **WHEN** a client sends `POST /api/v1/deliveries/L/cancel`
- **THEN** the response status is `409` with `Content-Type` `application/problem+json`, `title` `Conflict`, `status` `409`, a `detail` that mentions `processing` and `instance` `/api/v1/deliveries/L/cancel`
- **AND** `L` is still `processing` and its attempt's result is recorded normally when it finishes

#### Scenario: Finished deliveries cannot be cancelled
- **GIVEN** a `succeeded` delivery and a `dead_letter` delivery
- **WHEN** a client sends `POST /api/v1/deliveries/{id}/cancel` for each
- **THEN** each response status is `409` problem+json and neither delivery changes

#### Scenario: Cancel after a failed attempt returned it to the queue
- **GIVEN** a delivery `L` for which a cancel request got `409` while it was `processing`
- **AND** the attempt then failed with `503` and `L` became `retry_scheduled`
- **WHEN** a client sends `POST /api/v1/deliveries/L/cancel` again
- **THEN** the response status is `200` with `status` `cancelled`

#### Scenario: Cancel races with a claim
- **GIVEN** 20 due `pending` deliveries to a destination that answers `200`
- **WHEN** cancel requests for all 20 are sent while workers are claiming them
- **THEN** each delivery ends either `cancelled` with no attempt and a `200` cancel response, or `succeeded` with exactly one attempt and a `409` cancel response
- **AND** the destination receives no request for any `cancelled` delivery

#### Scenario: Unknown delivery
- **WHEN** a client sends `POST /api/v1/deliveries/6f1c3a7e-0000-4000-8000-000000000000/cancel` and no such delivery exists
- **THEN** the response status is `404` problem+json

#### Scenario: Malformed delivery id
- **WHEN** a client sends `POST /api/v1/deliveries/not-a-uuid/cancel`
- **THEN** the response status is `422` problem+json with an `errors` item whose `loc` ends with `"delivery_id"`

#### Scenario: Unauthenticated cancel
- **GIVEN** a `pending` delivery `L`
- **WHEN** a client sends `POST /api/v1/deliveries/L/cancel` without an `Authorization` header
- **THEN** the response status is `401` problem+json with `WWW-Authenticate: Bearer`
- **AND** `L` is still `pending`

#### Scenario: Cancel responses expose no destination secrets
- **GIVEN** a destination `https://hooks.example.com/t/url-token-777` with auth header value `dest-secret-123`, a `pending` delivery to it and a `succeeded` delivery to it
- **WHEN** a client cancels both (one `200`, one `409`)
- **THEN** neither response body contains `dest-secret-123` or `url-token-777`

