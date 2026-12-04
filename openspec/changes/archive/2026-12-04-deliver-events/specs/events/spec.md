## MODIFIED Requirements

### Requirement: Get event detail
`GET /api/v1/events/{event_id}` SHALL return `200` with the event summary members plus `headers`
(object of stored, redacted headers), `query_params` (object of stored, redacted query parameters),
`body`, `body_base64` and `deliveries`. When the stored body is valid UTF-8, `body` MUST be the
decoded text and `body_base64` MUST be `null`; otherwise `body` MUST be `null` and `body_base64`
MUST be the standard Base64 encoding of the stored bytes. An empty body is valid UTF-8 (`body` is
`""`). `deliveries` MUST be the list of all deliveries of the event, in the delivery representation,
ordered oldest first by `created_at` (ties broken by `id`); it is `[]` when the event has none. A
well-formed UUID that matches no event MUST return `404` problem+json; a malformed id MUST return
`422` problem+json.

#### Scenario: Text body
- **GIVEN** an event whose body is the UTF-8 bytes of `{"amount": 10, "note": "café"}`
- **WHEN** a client sends `GET /api/v1/events/{id}`
- **THEN** the response status is `200`, `body` is `{"amount": 10, "note": "café"}` and `body_base64` is `null`
- **AND** the response has the keys of the summary plus `headers`, `query_params`, `body`, `body_base64`, `deliveries`

#### Scenario: Binary body
- **GIVEN** an event whose body is the bytes `00 FF FE 80 0A`
- **WHEN** a client sends `GET /api/v1/events/{id}`
- **THEN** `body` is `null` and `body_base64` is `AP/+gAo=`

#### Scenario: Empty body
- **GIVEN** an event with an empty body
- **WHEN** a client sends `GET /api/v1/events/{id}`
- **THEN** `body` is `""` and `body_base64` is `null`

#### Scenario: Event with deliveries
- **GIVEN** an event accepted on an endpoint linked to two active destinations
- **WHEN** a client sends `GET /api/v1/events/{id}`
- **THEN** `deliveries` contains exactly the event's two deliveries, each with the members of the delivery representation

#### Scenario: Event without deliveries
- **GIVEN** an event accepted on an endpoint with no linked destinations
- **WHEN** a client sends `GET /api/v1/events/{id}`
- **THEN** `deliveries` is `[]`

#### Scenario: Unknown event
- **WHEN** a client sends `GET /api/v1/events/6f1c3a7e-0000-4000-8000-000000000000` and no such event exists
- **THEN** the response status is `404` problem+json

#### Scenario: Malformed event id
- **WHEN** a client sends `GET /api/v1/events/not-a-uuid`
- **THEN** the response status is `422` problem+json with an `errors` item whose `loc` ends with `"event_id"`
