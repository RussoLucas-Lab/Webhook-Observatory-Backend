## MODIFIED Requirements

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
