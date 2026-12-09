## MODIFIED Requirements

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
