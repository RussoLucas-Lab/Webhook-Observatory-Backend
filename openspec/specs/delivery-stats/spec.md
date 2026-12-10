# delivery-stats Specification

## Purpose
Admin-only aggregate statistics over stored events, deliveries and attempts, for a dashboard.
## Requirements
### Requirement: Statistics routes are admin-only and documented
The API SHALL serve `GET /api/v1/stats/overview` and `GET /api/v1/stats/timeseries`. Both MUST
require the admin API key exactly as every other route under `/api/v1` (see the `admin-auth`
capability); a missing or invalid key MUST get the same `401` `application/problem+json` response.
Both routes MUST be read-only: they MUST NOT change, insert, delete or lock any row. The OpenAPI
document SHALL declare for both operations the admin security scheme, a `200` response with the JSON
schema of their body, and the `401`, `422` (`ValidationProblemDetail`) and `500` problem responses
declared for every admin operation (see the `error-responses` capability). They have no path
parameter and MUST NOT declare `404`.

#### Scenario: Statistics without a key
- **WHEN** a client sends `GET /api/v1/stats/overview` or `GET /api/v1/stats/timeseries` without an `Authorization` header
- **THEN** each response status is `401` with content type `application/problem+json`
- **AND** the body contains no statistic

#### Scenario: Statistics in the OpenAPI document
- **WHEN** a client fetches `/openapi.json`
- **THEN** it has the paths `/api/v1/stats/overview` and `/api/v1/stats/timeseries` with operation `get`, each requiring the admin security scheme
- **AND** each declares `200`, `401`, `422` and `500`, with `422` referencing `ValidationProblemDetail`
- **AND** neither declares `404`

#### Scenario: Reading statistics does not block the worker
- **GIVEN** a due delivery
- **WHEN** a statistics request and a worker claim run at the same time
- **THEN** the worker claims the delivery without waiting for the statistics request

### Requirement: Statistics window
Both routes SHALL accept the optional query parameters `from` and `to`, ISO 8601 timestamps with a
UTC offset, defining the half-open window `[from, to)`: a row whose anchor timestamp equals `from` is
inside, one equal to `to` is outside. When neither is given, `to` SHALL be the time of the request
and `from` SHALL be `to` minus 24 hours. When only `from` is given, `to` SHALL be the time of the
request. When only `to` is given, `from` SHALL be `to` minus 24 hours. All computation is in UTC, and
the response SHALL echo the resolved `from` and `to` in UTC. A window in the future is allowed and
simply contains no rows.

The API MUST reject with `422` `application/problem+json` (the `ValidationProblemDetail` shape, with
`errors[].loc` as listed and a fixed `msg` that does not echo the submitted value):

| Condition | `errors[].loc` |
|---|---|
| `from` or `to` malformed or without a UTC offset (or a bare number) | `["query", "from"]` / `["query", "to"]` |
| resolved `from` is not strictly earlier than resolved `to` | `["query", "to"]` |
| resolved window longer than 366 days | `["query", "from"]` |

#### Scenario: Default window is the last 24 hours
- **GIVEN** one event received 2 hours ago and one received 30 hours ago
- **WHEN** a client sends `GET /api/v1/stats/overview` without `from` and `to`
- **THEN** the response status is `200`, `events_received` is `1`, and `to` minus `from` is exactly 24 hours, with `to` close to the time of the request

#### Scenario: Window bounds are half-open
- **GIVEN** events received at `10:00:00Z`, `11:00:00Z` and `12:00:00Z` on the same day
- **WHEN** a client sends `GET /api/v1/stats/overview?from=<day>T10:00:00Z&to=<day>T12:00:00Z`
- **THEN** `events_received` is `2`

#### Scenario: Offsets are converted to UTC
- **WHEN** a client sends `GET /api/v1/stats/overview?from=2026-01-15T12:00:00%2B02:00&to=2026-01-15T14:00:00%2B02:00`
- **THEN** the response has `from` `2026-01-15T10:00:00Z` and `to` `2026-01-15T12:00:00Z`

#### Scenario: Inverted or empty window
- **WHEN** a client sends `GET /api/v1/stats/overview?from=2026-01-15T12:00:00Z&to=2026-01-15T10:00:00Z`, or the same request with `from` equal to `to`
- **THEN** each response status is `422` problem+json with an `errors` item whose `loc` is `["query", "to"]`

#### Scenario: Window too long
- **WHEN** a client sends `GET /api/v1/stats/overview?from=2025-01-01T00:00:00Z&to=2026-01-03T00:00:00Z` (367 days)
- **THEN** the response status is `422` problem+json with an `errors` item whose `loc` is `["query", "from"]`

#### Scenario: Window of exactly the maximum length
- **WHEN** a client sends `GET /api/v1/stats/overview?from=2025-01-01T00:00:00Z&to=2026-01-02T00:00:00Z` (366 days)
- **THEN** the response status is `200`

#### Scenario: Malformed or naive timestamps
- **WHEN** a client sends `GET /api/v1/stats/overview?from=yesterday` or `GET /api/v1/stats/timeseries?to=2026-01-15T12:00:00` (no offset)
- **THEN** each response status is `422` problem+json with an `errors` item whose `loc` ends with `"from"` and `"to"` respectively
- **AND** no response body contains the submitted value

### Requirement: Statistics filters
Both routes SHALL accept the optional filters `endpoint_id` (UUID) and `destination_id` (UUID),
combined with AND. A malformed UUID MUST be rejected with `422` problem+json whose `errors[].loc`
ends with the parameter name. A filter naming an endpoint or destination that does not exist MUST
return `200` with every count `0`, not `404`. Endpoints and destinations of every status (including
revoked endpoints and disabled destinations) MUST be included. The filters apply as follows:

| Metric | `endpoint_id` | `destination_id` |
|---|---|---|
| events | the event's `endpoint_id` | events that have at least one delivery (replays included) to that destination |
| deliveries | the delivery's event's `endpoint_id` | the delivery's `destination_id` |
| attempts | the attempt's delivery's event's `endpoint_id` | the attempt's delivery's `destination_id` |

#### Scenario: Filter by endpoint
- **GIVEN** endpoint `E1` received 2 events in the window, each with one delivery, and endpoint `E2` received 1 event in the window with one delivery
- **WHEN** a client sends `GET /api/v1/stats/overview?endpoint_id=E1` with that window
- **THEN** `events_received` is `2` and `deliveries.total` is `2`

#### Scenario: Filter by destination
- **GIVEN** in the window, event `A` has deliveries to destinations `D1` and `D2`, event `B` has a delivery to `D2` only, and event `C` has no delivery
- **WHEN** a client sends `GET /api/v1/stats/overview?destination_id=D1` with that window
- **THEN** `events_received` is `1` (event `A`) and `deliveries.total` is `1`
- **AND** with `destination_id=D2` instead, `events_received` is `2` and `deliveries.total` is `2`

#### Scenario: Both filters combine
- **GIVEN** in the window, endpoint `E1` received events with deliveries to `D1` and to `D2`, and endpoint `E2` received an event with a delivery to `D1`
- **WHEN** a client sends `GET /api/v1/stats/overview?endpoint_id=E1&destination_id=D1` with that window
- **THEN** `deliveries.total` counts only the delivery of `E1`'s event to `D1`

#### Scenario: Unknown filter target
- **WHEN** a client sends `GET /api/v1/stats/overview?endpoint_id=6f1c3a7e-0000-4000-8000-000000000000` and no such endpoint exists
- **THEN** the response status is `200`, `events_received`, `deliveries.total` and `attempts.total` are `0`, and every `deliveries.by_status` member is `0`

#### Scenario: Malformed filter
- **WHEN** a client sends `GET /api/v1/stats/timeseries?destination_id=not-a-uuid`
- **THEN** the response status is `422` problem+json with an `errors` item whose `loc` ends with `"destination_id"`

### Requirement: Overview statistics
`GET /api/v1/stats/overview` SHALL answer `200` with a JSON body with exactly these members:

- `from`, `to`: the resolved window, UTC.
- `events_received`: the number of stored events whose `received_at` is in the window.
- `deliveries`: deliveries whose `created_at` is in the window, counted by their status **at the
  time of the request**:
  - `total`: their number (replays included);
  - `by_status`: an object with exactly one integer member for each delivery status — `pending`,
    `processing`, `retry_scheduled`, `succeeded`, `dead_letter`, `cancelled` — present even when `0`;
    the members add up to `total`;
  - `success_rate`: `succeeded / (succeeded + dead_letter)`, a number between `0` and `1` rounded to
    4 decimal places, or `null` when `succeeded + dead_letter` is `0`. `cancelled` and non-terminal
    deliveries are not part of the rate.
- `attempts`: attempts whose `started_at` is in the window, of any outcome (including
  `in_progress` and `abandoned`):
  - `total`: their number;
  - `retries`: the number of them with `attempt_number` greater than `1` (a replay is a new delivery
    whose first attempt is not a retry);
  - `latency_ms`: `{avg, p95, sample_count}` over those attempts that have a recorded duration (a
    request was sent): `sample_count` is their number, `avg` their mean duration in milliseconds and
    `p95` the continuous (linearly interpolated) 95th percentile, both rounded to 1 decimal place;
    `avg` and `p95` are `null` when `sample_count` is `0`.

All counts in one response MUST come from one consistent view of the database. The body MUST NOT
contain any id, URL, header, token, secret or payload data.

#### Scenario: Counts match seeded data
- **GIVEN** in the window: 3 events; deliveries in statuses `succeeded` (3), `dead_letter` (1), `retry_scheduled` (1) and `cancelled` (1); and outside the window 1 more event with a `succeeded` delivery
- **WHEN** a client sends `GET /api/v1/stats/overview` with that window
- **THEN** `events_received` is `3`
- **AND** `deliveries.total` is `6` and `deliveries.by_status` is `{"pending": 0, "processing": 0, "retry_scheduled": 1, "succeeded": 3, "dead_letter": 1, "cancelled": 1}`
- **AND** `deliveries.success_rate` is `0.75`

#### Scenario: No terminal delivery gives no success rate
- **GIVEN** the only delivery in the window is `pending`
- **WHEN** a client requests the overview for that window
- **THEN** `deliveries.success_rate` is `null` and `deliveries.by_status.pending` is `1`

#### Scenario: Empty window
- **GIVEN** no event, delivery or attempt in the window
- **WHEN** a client requests the overview for that window
- **THEN** every count is `0`, `deliveries.success_rate` is `null`, `attempts.latency_ms.sample_count` is `0`, and `attempts.latency_ms.avg` and `attempts.latency_ms.p95` are `null`

#### Scenario: Attempts, retries and latency
- **GIVEN** in the window, delivery `X` has attempts 1 (`retryable_error`, 100 ms), 2 (`retryable_error`, 300 ms) and 3 (`success`, 200 ms), and delivery `Y` has attempt 1 (`permanent_error`, no duration because no request was sent)
- **WHEN** a client requests the overview for that window
- **THEN** `attempts.total` is `4` and `attempts.retries` is `2`
- **AND** `attempts.latency_ms` is `{"avg": 200.0, "p95": 290.0, "sample_count": 3}`

#### Scenario: Deliveries are anchored at creation, attempts at start
- **GIVEN** a delivery created at `09:50Z` whose only attempt started at `10:05Z`
- **WHEN** a client requests the overview with `from=<day>T10:00:00Z&to=<day>T11:00:00Z`
- **THEN** `deliveries.total` is `0` and `attempts.total` is `1`

#### Scenario: Status is read at request time
- **GIVEN** a delivery created in the window that is `retry_scheduled`
- **WHEN** a client requests the overview, the worker then delivers it successfully, and the client requests the same window again
- **THEN** the first response counts it under `retry_scheduled` and the second under `succeeded`

#### Scenario: Replays are counted as deliveries
- **GIVEN** an event in the window with one `dead_letter` delivery to `D` and a replay delivery to `D` that `succeeded`, both created in the window
- **WHEN** a client requests the overview for that window
- **THEN** `deliveries.total` is `2` and `deliveries.success_rate` is `0.5`

#### Scenario: Nothing sensitive in the overview
- **GIVEN** an endpoint with token `T`, a destination with URL `https://hook.example/path?key=url-marker-777`, and an event with body `payload-marker-555` delivered in the window
- **WHEN** a client requests the overview for that window
- **THEN** the body contains none of `T`, `url-marker-777`, `hook.example`, `payload-marker-555`, the event id or the delivery id

### Requirement: Timeseries statistics
`GET /api/v1/stats/timeseries` SHALL accept the window and filters above and a `bucket` query
parameter, `hour` or `day`, defaulting to `hour`. Buckets are UTC-aligned intervals
`[start, start + 1 hour)` or `[start, start + 1 day)` (`start` truncated to the hour, or to
`00:00:00Z`). The response SHALL answer `200` with `from`, `to`, `bucket` and `buckets`: one item for
**every** aligned bucket that overlaps the window — from the bucket containing `from` to the bucket
containing the last instant before `to` — ordered by `start` ascending, with no gaps. Each item has:

- `start`: the bucket start, UTC;
- `events_received`: events whose `received_at` is in both the bucket and the window;
- `deliveries`: `{total, by_status}` as in the overview, for deliveries whose `created_at` is in both
  the bucket and the window.

A bucket with no rows MUST be present with every count `0`. When `from` or `to` is not on a bucket
boundary, the first or last bucket is partial: it counts only rows inside the window, so summing `events_received` or
`deliveries.total` over all buckets equals the overview value for the same window and filters.

The API MUST reject with `422` problem+json (`ValidationProblemDetail`) a `bucket` other than `hour`
or `day` (`errors[].loc` `["query", "bucket"]`), a window that would produce more than 744 buckets
(`errors[].loc` `["query", "bucket"]`), and every window error of the "Statistics window"
requirement.

#### Scenario: Hourly buckets are zero-filled
- **GIVEN** events received at `10:15Z`, `10:45Z` and `12:30Z`, the first with a `succeeded` delivery created at `10:15Z`
- **WHEN** a client sends `GET /api/v1/stats/timeseries?from=<day>T10:00:00Z&to=<day>T13:00:00Z&bucket=hour`
- **THEN** `buckets` has 3 items with `start` `10:00Z`, `11:00Z` and `12:00Z`
- **AND** their `events_received` are `2`, `0` and `1`
- **AND** the first bucket's `deliveries.by_status.succeeded` is `1`, and the `11:00Z` bucket has `deliveries.total` `0` with every `by_status` member `0`

#### Scenario: Daily buckets
- **GIVEN** 2 events received on `2026-01-10`, none on `2026-01-11`, and 1 on `2026-01-12` with a `dead_letter` delivery
- **WHEN** a client sends `GET /api/v1/stats/timeseries?from=2026-01-10T00:00:00Z&to=2026-01-13T00:00:00Z&bucket=day`
- **THEN** `buckets` has 3 items with `start` `2026-01-10T00:00:00Z`, `2026-01-11T00:00:00Z` and `2026-01-12T00:00:00Z`
- **AND** their `events_received` are `2`, `0` and `1`, and the last bucket's `deliveries.by_status.dead_letter` is `1`

#### Scenario: Partial first and last buckets
- **GIVEN** events received at `10:10Z`, `10:40Z` and `13:20Z`
- **WHEN** a client sends `GET /api/v1/stats/timeseries?from=<day>T10:30:00Z&to=<day>T13:15:00Z&bucket=hour`
- **THEN** `buckets` has 4 items with `start` `10:00Z`, `11:00Z`, `12:00Z` and `13:00Z`
- **AND** their `events_received` are `1`, `0`, `0` and `0` (the `10:10Z` and `13:20Z` events are outside the window)

#### Scenario: Window end on a bucket boundary
- **WHEN** a client sends `GET /api/v1/stats/timeseries?from=<day>T10:00:00Z&to=<day>T12:00:00Z&bucket=hour`
- **THEN** `buckets` has exactly 2 items, `10:00Z` and `11:00Z`

#### Scenario: Buckets add up to the overview
- **GIVEN** any set of events and deliveries
- **WHEN** a client requests the timeseries and the overview with the same window and filters
- **THEN** the sum of `events_received` over `buckets` equals the overview's `events_received`, and the sum of each `deliveries.by_status` member equals the overview's member

#### Scenario: Default bucket and window
- **WHEN** a client sends `GET /api/v1/stats/timeseries` without parameters
- **THEN** `bucket` is `hour` and `buckets` has 24 items, or 25 when the request time is not on an hour boundary

#### Scenario: Filters apply per bucket
- **GIVEN** in one hour, endpoint `E1` received 2 events and endpoint `E2` received 1 event
- **WHEN** a client requests that hour's timeseries with `endpoint_id=E1`
- **THEN** that bucket's `events_received` is `2`

#### Scenario: Invalid bucket
- **WHEN** a client sends `GET /api/v1/stats/timeseries?bucket=week`
- **THEN** the response status is `422` problem+json with an `errors` item whose `loc` is `["query", "bucket"]`

#### Scenario: Too many buckets
- **WHEN** a client sends `GET /api/v1/stats/timeseries?from=2026-01-01T00:00:00Z&to=2026-02-01T01:00:00Z&bucket=hour` (745 hourly buckets)
- **THEN** the response status is `422` problem+json with an `errors` item whose `loc` is `["query", "bucket"]`
- **AND** the same window with `bucket=day` answers `200` with 32 buckets

#### Scenario: Maximum number of buckets
- **WHEN** a client sends `GET /api/v1/stats/timeseries?from=2026-01-01T00:00:00Z&to=2026-02-01T00:00:00Z&bucket=hour` (744 hourly buckets)
- **THEN** the response status is `200` and `buckets` has 744 items

### Requirement: Statistics reflect only stored data
Statistics SHALL be computed from the rows stored at the time of the request. Events deleted by
retention (see the `data-retention` capability), together with their deliveries and attempts, MUST
NOT be counted. The API MUST NOT reject a window because it reaches back further than
`RETENTION_DAYS`; such windows report what is still stored.

#### Scenario: Purged events are not counted
- **GIVEN** `RETENTION_DAYS` is `7`, and an event received 10 days ago whose only delivery is `succeeded` was deleted by a retention sweep
- **WHEN** a client requests the overview for a window covering 10 days ago
- **THEN** the response status is `200` and that event and its delivery are not counted

#### Scenario: Kept old events are counted
- **GIVEN** `RETENTION_DAYS` is `7`, and an event received 10 days ago whose only delivery is still `retry_scheduled`, so retention kept it
- **WHEN** a client requests the overview for a window covering 10 days ago
- **THEN** `events_received` is `1` and `deliveries.by_status.retry_scheduled` is `1`

