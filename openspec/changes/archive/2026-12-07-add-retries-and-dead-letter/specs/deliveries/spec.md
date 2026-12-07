## ADDED Requirements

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
