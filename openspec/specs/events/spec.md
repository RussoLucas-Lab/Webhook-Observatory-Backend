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
unknown), `received_at` (ISO 8601 timestamp with UTC offset) and `delivery_summary` (object; see
"Delivery summary"). The summary MUST NOT include the body, the headers or the query parameters.
All examples below assume a valid admin key is sent.

#### Scenario: List item shape
- **GIVEN** one event was ingested
- **WHEN** a client sends `GET /api/v1/events`
- **THEN** the single item has exactly the keys `id`, `endpoint_id`, `project_id`, `external_event_id`, `method`, `content_type`, `body_size`, `source_ip`, `received_at`, `delivery_summary`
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
`from` (timestamp; events received at or after it), `to` (timestamp; events received strictly
before it) and `delivery_status` (an `overall_status` value; see "Filter events by overall delivery
status"). `from` and `to` MUST be ISO 8601 timestamps with a UTC offset; a timestamp without an
offset, a malformed timestamp, a malformed UUID, or an `external_event_id` that is empty or longer
than 255 characters MUST be rejected with `422` problem+json whose `errors[].loc` ends with the
parameter name. A filter naming an endpoint or project that does not exist, or an
`external_event_id` no event has, MUST return `200` with no items, not `404`. Events of every
endpoint status (including disabled and revoked endpoints) MUST be listed. The number of database
queries a list request runs MUST NOT grow with the number of items on the page.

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

#### Scenario: Query count does not depend on page size
- **GIVEN** 60 events, each with three deliveries in different statuses
- **WHEN** a client sends `GET /api/v1/events?limit=5` and then `GET /api/v1/events?limit=50`, each with and without `delivery_status=in_progress`
- **THEN** every request runs the same number of database queries, independent of `limit`

### Requirement: Get event detail
`GET /api/v1/events/{event_id}` SHALL return `200` with the event summary members (including
`delivery_summary`) plus `headers` (object of stored, redacted headers), `query_params` (object of
stored, redacted query parameters), `body`, `body_base64` and `deliveries`. When the stored body is
valid UTF-8, `body` MUST be the decoded text and `body_base64` MUST be `null`; otherwise `body` MUST
be `null` and `body_base64` MUST be the standard Base64 encoding of the stored bytes. An empty body is
valid UTF-8 (`body` is `""`). `deliveries` MUST be the list of all deliveries of the event, in the
delivery representation, ordered oldest first by `created_at` (ties broken by `id`); it is `[]` when
the event has none. `delivery_summary.total` MUST equal the length of `deliveries`, and each
`delivery_summary.by_status` count MUST equal the number of items of `deliveries` with that
`status`. A well-formed UUID that matches no event MUST return `404` problem+json; a malformed id MUST
return `422` problem+json.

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
- **AND** `delivery_summary.total` is `2` and `delivery_summary.by_status.pending` is `2` while the worker is not running

#### Scenario: Event without deliveries
- **GIVEN** an event accepted on an endpoint with no linked destinations
- **WHEN** a client sends `GET /api/v1/events/{id}`
- **THEN** `deliveries` is `[]` and `delivery_summary.overall_status` is `no_deliveries`

#### Scenario: Detail and list summaries agree
- **GIVEN** an event with one `succeeded`, one `dead_letter` and one `cancelled` delivery
- **WHEN** a client sends `GET /api/v1/events/{id}` and `GET /api/v1/events`
- **THEN** the detail's `delivery_summary` equals the list item's `delivery_summary`
- **AND** its counts match the `status` values in the detail's `deliveries`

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

### Requirement: Delivery summary
Every event representation (list item and detail) SHALL include a `delivery_summary` object with
exactly the members `total` (integer), `by_status` (object) and `overall_status` (string), computed
from all deliveries of the event at the time of the request, including replays (`is_replay`
`true`). `by_status` MUST have exactly the six members `pending`, `processing`, `retry_scheduled`,
`succeeded`, `dead_letter` and `cancelled`, each an integer count of the event's deliveries in that
status, `0` when none. `total` MUST equal the sum of the six counts and the number of the event's
deliveries. `overall_status` MUST be derived by the first matching rule:

1. `total` is `0` → `no_deliveries`
2. `dead_letter` > 0 → `failed`
3. `pending` + `processing` + `retry_scheduled` > 0 → `in_progress`
4. `succeeded` > 0 → `succeeded`
5. otherwise (every delivery is `cancelled`) → `cancelled`

The summary MUST contain only these counts and the derived value: no destination id, URL,
credential, error text or payload. All examples below assume a valid admin key is sent.

#### Scenario: Event without deliveries
- **GIVEN** an event accepted on an endpoint with no linked destinations
- **WHEN** a client sends `GET /api/v1/events`
- **THEN** the item's `delivery_summary` is `{"total": 0, "by_status": {"pending": 0, "processing": 0, "retry_scheduled": 0, "succeeded": 0, "dead_letter": 0, "cancelled": 0}, "overall_status": "no_deliveries"}`

#### Scenario: Dead letter makes the event failed
- **GIVEN** an event with one `dead_letter` delivery and one `succeeded` delivery
- **WHEN** a client sends `GET /api/v1/events`
- **THEN** the item's `delivery_summary` has `total` `2`, `by_status.dead_letter` `1`, `by_status.succeeded` `1`, every other count `0`, and `overall_status` `failed`

#### Scenario: Failed wins over in progress
- **GIVEN** an event with one `dead_letter` delivery and one `retry_scheduled` delivery
- **WHEN** a client sends `GET /api/v1/events`
- **THEN** the item's `overall_status` is `failed`

#### Scenario: Active deliveries make the event in progress
- **GIVEN** three events: one with a `pending` and a `succeeded` delivery, one with a `processing` delivery, and one with a `retry_scheduled` and a `cancelled` delivery
- **WHEN** a client sends `GET /api/v1/events`
- **THEN** each of the three items has `overall_status` `in_progress`
- **AND** each item's `by_status` counts match its deliveries, with zeros for the other statuses

#### Scenario: All delivered
- **GIVEN** an event whose two deliveries are both `succeeded`
- **WHEN** a client sends `GET /api/v1/events`
- **THEN** the item's `delivery_summary` has `total` `2`, `by_status.succeeded` `2` and `overall_status` `succeeded`

#### Scenario: Succeeded with a cancelled delivery
- **GIVEN** an event with one `succeeded` delivery and one `cancelled` delivery
- **WHEN** a client sends `GET /api/v1/events`
- **THEN** the item's `overall_status` is `succeeded`

#### Scenario: All cancelled
- **GIVEN** an event whose only two deliveries were both cancelled while `pending`
- **WHEN** a client sends `GET /api/v1/events`
- **THEN** the item's `delivery_summary` has `total` `2`, `by_status.cancelled` `2` and `overall_status` `cancelled`

#### Scenario: Replays are counted
- **GIVEN** event `E` whose only delivery is `dead_letter`, and a replay of `E` that the worker then delivered successfully
- **WHEN** a client sends `GET /api/v1/events/E`
- **THEN** `delivery_summary` has `total` `2`, `by_status.dead_letter` `1`, `by_status.succeeded` `1` and `overall_status` `failed`

#### Scenario: A pending replay of a never-delivered event
- **GIVEN** event `E` accepted with no linked destinations, then replayed to an active destination while the worker is not running
- **WHEN** a client sends `GET /api/v1/events`
- **THEN** the item for `E` has `total` `1`, `by_status.pending` `1` and `overall_status` `in_progress`

#### Scenario: Summary reflects the current state
- **GIVEN** an event whose only delivery is `pending`, so its `overall_status` is `in_progress`
- **WHEN** the worker delivers it successfully and a client sends `GET /api/v1/events` again
- **THEN** the item's `by_status.pending` is `0`, `by_status.succeeded` is `1` and `overall_status` is `succeeded`

#### Scenario: Summary exposes no delivery details
- **GIVEN** an event with a `dead_letter` delivery to a destination with an auth header
- **WHEN** a client sends `GET /api/v1/events`
- **THEN** the item's `delivery_summary` has exactly the keys `total`, `by_status`, `overall_status`, and the response contains neither the destination URL nor its auth header value

### Requirement: Filter events by overall delivery status
`GET /api/v1/events` SHALL accept an optional `delivery_status` query parameter whose value is one of
`no_deliveries`, `failed`, `in_progress`, `succeeded`, `cancelled`. When present, the list MUST
contain only events whose `delivery_summary.overall_status` at the time of the request equals that
value. It MUST combine with AND with every other filter and MUST follow the pagination contract
unchanged: ordering, `limit`, `cursor` and `next_cursor` behave as without the filter, and following
`next_cursor` (keeping the filter) returns every matching event exactly once. Any other value MUST be
rejected with `422` problem+json whose `errors[].loc` ends with `"delivery_status"`. A value that
matches no event MUST return `200` with no items.

#### Scenario: Filter returns only matching events
- **GIVEN** events `A` (`failed`), `B` (`succeeded`), `C` (`in_progress`), `D` (`no_deliveries`) and `F` (`cancelled`)
- **WHEN** a client sends `GET /api/v1/events?delivery_status=failed`, then `succeeded`, `in_progress`, `no_deliveries` and `cancelled`
- **THEN** the responses contain exactly `A`, `B`, `C`, `D` and `F` respectively
- **AND** every returned item's `delivery_summary.overall_status` equals the requested value

#### Scenario: Filter combines with other filters
- **GIVEN** endpoint `E1` received a `failed` event `A` and a `succeeded` event `B`, and endpoint `E2` received a `failed` event `C`
- **WHEN** a client sends `GET /api/v1/events?delivery_status=failed&endpoint_id=E1`
- **THEN** `items` contains exactly `A`

#### Scenario: Filter combines with pagination
- **GIVEN** 5 `failed` events and 4 `succeeded` events, interleaved in time
- **WHEN** a client sends `GET /api/v1/events?delivery_status=failed&limit=2` and follows `next_cursor` (keeping the filter) until it is `null`
- **THEN** it receives pages of 2, 2 and 1 items, all 5 `failed` events exactly once, newest first, and no `succeeded` event

#### Scenario: No matching event
- **GIVEN** no event has `overall_status` `cancelled`
- **WHEN** a client sends `GET /api/v1/events?delivery_status=cancelled`
- **THEN** the response status is `200` with `{"items": [], "next_cursor": null}`

#### Scenario: Invalid delivery status filter
- **WHEN** a client sends `GET /api/v1/events?delivery_status=dead_letter`, `GET /api/v1/events?delivery_status=FAILED` or `GET /api/v1/events?delivery_status=`
- **THEN** each response status is `422` problem+json with an `errors` item whose `loc` ends with `"delivery_status"`

#### Scenario: Unauthenticated filtered list
- **GIVEN** one `failed` event exists
- **WHEN** a client sends `GET /api/v1/events?delivery_status=failed` without an `Authorization` header
- **THEN** the response status is `401` and the body contains no event data

