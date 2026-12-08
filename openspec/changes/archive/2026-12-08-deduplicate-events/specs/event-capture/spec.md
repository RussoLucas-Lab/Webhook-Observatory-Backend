## MODIFIED Requirements

### Requirement: Accept a webhook on an active endpoint
`POST /ingest/{token}` SHALL accept a request of any content type for the endpoint whose token is
`{token}` when that endpoint's status is `active` and, if the endpoint has a signature secret, the
request carries a valid signature (see the `signature-verification` capability). It MUST NOT require
or check the admin API key. Unless the request is a duplicate (see below), it SHALL store the
request as a new event of that endpoint and only after the event is durably stored respond `202`
with a JSON body with exactly the members `event_id` (UUID of the stored event), `status` (the
string `accepted`) and `received_at` (ISO 8601 timestamp with UTC offset, equal to the stored
event's `received_at`). Each request answered `202` MUST create exactly one new event. An endpoint
without a signature secret MUST NOT require any signature. When the endpoint has an
`event_id_header` and the request repeats the id of an event already stored for that endpoint, the
request is a duplicate: it creates no event and gets the `200` response defined by the
`event-deduplication` capability instead of `202`. An endpoint without an `event_id_header` MUST
store every such request as a new event, even when two requests are identical.

#### Scenario: JSON webhook accepted
- **GIVEN** an active endpoint `E` with token `T`
- **WHEN** a sender sends `POST /ingest/T` with `Content-Type: application/json` and body `{"type":"payment.succeeded"}`
- **THEN** the response status is `202` with keys exactly `event_id`, `status`, `received_at` and `status` `accepted`
- **AND** `GET /api/v1/events/{event_id}` returns that event with `endpoint_id` `E`, `method` `POST`, `content_type` `application/json` and `body_size` `28`

#### Scenario: Every request is a new event
- **GIVEN** an active endpoint with token `T` and no `event_id_header`
- **WHEN** a sender sends the same `POST /ingest/T` request twice
- **THEN** both responses are `202` with different `event_id` values

#### Scenario: Repeated event id is not a new event
- **GIVEN** an active endpoint with token `T` and `event_id_header` `X-Event-Id`
- **WHEN** a sender sends the same `POST /ingest/T` request twice, with header `X-Event-Id: evt_123`
- **THEN** the first response is `202` with `status` `accepted`
- **AND** the second response is `200` with `status` `duplicate` and the same `event_id`

#### Scenario: No admin key needed
- **GIVEN** an active endpoint with token `T`
- **WHEN** a sender sends `POST /ingest/T` without an `Authorization` header
- **THEN** the response status is `202`

#### Scenario: No signature needed without a secret
- **GIVEN** an active endpoint with token `T` and `has_signature_secret` `false`
- **WHEN** a sender sends `POST /ingest/T` without an `X-Signature` header
- **THEN** the response status is `202`
