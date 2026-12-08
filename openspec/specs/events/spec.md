# events Specification

## Purpose
How the admin API lists, filters and shows stored events and returns their raw bodies.
## Requirements
### Requirement: Event summary representation
In admin list responses an event SHALL be represented as a JSON object with exactly the members `id`
(UUID), `endpoint_id` (UUID), `project_id` (UUID of the endpoint's project), `external_event_id`
(string: the provider's event id the event was stored with, or `null` when it has none; see the
`event-deduplication` capability), `method` (string), `content_type` (string, or `null` when the
request had no `Content-Type`), `body_size` (integer, bytes), `source_ip` (string, or `null` when
unknown) and `received_at` (ISO 8601 timestamp with UTC offset). The summary MUST NOT include the
body, the headers or the query parameters. All examples below assume a valid admin key is sent.

#### Scenario: List item shape
- **GIVEN** one event was ingested
- **WHEN** a client sends `GET /api/v1/events`
- **THEN** the single item has exactly the keys `id`, `endpoint_id`, `project_id`, `external_event_id`, `method`, `content_type`, `body_size`, `source_ip`, `received_at`
- **AND** `received_at` parses as a timezone-aware ISO 8601 timestamp in UTC

#### Scenario: Event without an external id
- **GIVEN** one event was ingested on an endpoint without `event_id_header`
- **WHEN** a client sends `GET /api/v1/events`
- **THEN** the item's `external_event_id` is `null`

#### Scenario: Event with an external id
- **GIVEN** an endpoint with `event_id_header` `X-Event-Id` accepted a request with `X-Event-Id: evt_123` as event `V`
- **WHEN** a client sends `GET /api/v1/events` and `GET /api/v1/events/V`
- **THEN** the list item and the detail both have `external_event_id` `evt_123`

### Requirement: List events
`GET /api/v1/events` SHALL return events following the pagination contract (see the `pagination`
capability): newest first by `received_at` (ties broken by `id`), `limit`/`cursor` parameters,
`{items, next_cursor}` body and `422` on invalid pagination parameters. It SHALL accept these optional
filters, combined with AND: `endpoint_id` (UUID), `project_id` (UUID), `external_event_id` (string
of 1 to 255 characters; events whose `external_event_id` is exactly that value, case-sensitive),
`from` (timestamp; events received at or after it) and `to` (timestamp; events received strictly
before it). `from` and `to` MUST be ISO 8601 timestamps with a UTC offset; a timestamp without an
offset, a malformed timestamp, a malformed UUID, or an `external_event_id` that is empty or longer
than 255 characters MUST be rejected with `422` problem+json whose `errors[].loc` ends with the
parameter name. A filter naming an endpoint or project that does not exist, or an
`external_event_id` no event has, MUST return `200` with no items, not `404`. Events of every
endpoint status (including disabled and revoked endpoints) MUST be listed.

#### Scenario: Newest first
- **GIVEN** events `A`, `B`, `C` were ingested in that order
- **WHEN** a client sends `GET /api/v1/events`
- **THEN** `items` lists `C`, `B`, `A` and `next_cursor` is `null`

#### Scenario: Filter by endpoint
- **GIVEN** endpoint `E1` received events `A` and `B` and endpoint `E2` received event `C`
- **WHEN** a client sends `GET /api/v1/events?endpoint_id=E1`
- **THEN** `items` lists `B`, `A` only

#### Scenario: Filter by project
- **GIVEN** project `P` has endpoints `E1` and `E2`, project `Q` has endpoint `E3`, and each endpoint received one event
- **WHEN** a client sends `GET /api/v1/events?project_id=P`
- **THEN** `items` contains the events of `E1` and `E2` only, each with `project_id` `P`

#### Scenario: Filter by external event id
- **GIVEN** endpoints `E1` and `E2`, both with `event_id_header` `X-Event-Id`; `E1` stored events with ids `evt_1` and `evt_2`, and `E2` stored an event with id `evt_1`
- **WHEN** a client sends `GET /api/v1/events?external_event_id=evt_1`
- **THEN** `items` contains exactly the two events with `external_event_id` `evt_1`, one of `E1` and one of `E2`
- **WHEN** the client sends `GET /api/v1/events?external_event_id=evt_1&endpoint_id=E1`
- **THEN** `items` contains exactly one event, of `E1`

#### Scenario: External event id filter is exact
- **GIVEN** an event with `external_event_id` `evt_123`
- **WHEN** a client sends `GET /api/v1/events?external_event_id=evt_12`, `GET /api/v1/events?external_event_id=EVT_123` or `GET /api/v1/events?external_event_id=evt_unknown`
- **THEN** each response status is `200` with `{"items": [], "next_cursor": null}`

#### Scenario: Time window
- **GIVEN** events received at `10:00`, `11:00` and `12:00` UTC on the same day
- **WHEN** a client sends `GET /api/v1/events?from=<day>T11:00:00Z&to=<day>T12:00:00Z`
- **THEN** `items` contains only the `11:00` event

#### Scenario: Filters combine with pagination
- **GIVEN** endpoint `E1` received 5 events and endpoint `E2` received 3 events, interleaved in time
- **WHEN** a client sends `GET /api/v1/events?endpoint_id=E1&limit=2` and follows `next_cursor` (keeping the filter) until it is `null`
- **THEN** it receives pages of 2, 2 and 1 items, all 5 events of `E1` exactly once, newest first

#### Scenario: Unknown filter target
- **WHEN** a client sends `GET /api/v1/events?endpoint_id=6f1c3a7e-0000-4000-8000-000000000000` and no such endpoint exists
- **THEN** the response status is `200` with `{"items": [], "next_cursor": null}`

#### Scenario: Events of revoked endpoints remain listed
- **GIVEN** endpoint `E` received event `A` and was then revoked
- **WHEN** a client sends `GET /api/v1/events?endpoint_id=E`
- **THEN** `items` contains `A`

#### Scenario: Invalid filters
- **WHEN** a client sends `GET /api/v1/events?endpoint_id=not-a-uuid`, `GET /api/v1/events?from=yesterday` or `GET /api/v1/events?to=2026-01-15T12:00:00` (no offset)
- **THEN** each response status is `422` problem+json with an `errors` item whose `loc` ends with `"endpoint_id"`, `"from"` and `"to"` respectively

#### Scenario: Invalid external event id filter
- **WHEN** a client sends `GET /api/v1/events?external_event_id=` (empty) or `GET /api/v1/events?external_event_id=` followed by 256 characters
- **THEN** each response status is `422` problem+json with an `errors` item whose `loc` ends with `"external_event_id"`

#### Scenario: Invalid pagination parameter
- **WHEN** a client sends `GET /api/v1/events?limit=201`
- **THEN** the response status is `422` with an `errors` item whose `loc` ends with `"limit"`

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

### Requirement: Download the raw body
`GET /api/v1/events/{event_id}/body` SHALL return `200` with exactly the stored body bytes. Its
`Content-Type` header MUST be the stored content type unchanged (no charset or other parameter
added), or `application/octet-stream` when the event has no content type. Because the content is
supplied by an untrusted sender, the response MUST also carry `X-Content-Type-Options: nosniff`,
`Content-Disposition: attachment` and `Content-Security-Policy: sandbox`. Unknown ids MUST return
`404` problem+json and malformed ids `422` problem+json.

#### Scenario: Bytes and content type preserved
- **GIVEN** an event received with `Content-Type: text/plain` and body `héllo` (UTF-8)
- **WHEN** a client sends `GET /api/v1/events/{id}/body`
- **THEN** the response status is `200`, the body is exactly the stored bytes and `Content-Type` is exactly `text/plain`

#### Scenario: No content type
- **GIVEN** an event received without a `Content-Type` header
- **WHEN** a client sends `GET /api/v1/events/{id}/body`
- **THEN** `Content-Type` is `application/octet-stream`

#### Scenario: Untrusted HTML is not rendered
- **GIVEN** an event received with `Content-Type: text/html` and body `<script>alert(1)</script>`
- **WHEN** a client sends `GET /api/v1/events/{id}/body`
- **THEN** the response carries `X-Content-Type-Options: nosniff`, a `Content-Disposition` starting with `attachment` and `Content-Security-Policy: sandbox`

#### Scenario: Unknown event body
- **WHEN** a client sends `GET /api/v1/events/6f1c3a7e-0000-4000-8000-000000000000/body` and no such event exists
- **THEN** the response status is `404` problem+json

### Requirement: Event routes are admin-only
Every event read route SHALL live under `/api/v1` and therefore require the admin API key (see the
`admin-auth` capability). A request without valid credentials MUST NOT reveal any event, header or
body.

#### Scenario: Unauthenticated list
- **GIVEN** one event exists
- **WHEN** a client sends `GET /api/v1/events` without an `Authorization` header
- **THEN** the response status is `401` and the body contains no event data

#### Scenario: Unauthenticated body download
- **GIVEN** an event exists with id `X`
- **WHEN** a client sends `GET /api/v1/events/X/body` with a wrong key
- **THEN** the response status is `401` and the body is not the event's payload

