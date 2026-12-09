## ADDED Requirements

### Requirement: Delivery log records carry the delivery context
The worker SHALL put the delivery context on every log record it writes while it processes a
claimed delivery attempt (from the claim until the result is recorded): the members `delivery_id`, `event_id` and
`attempt_number` of that attempt, in the format of the `structured-logging` capability, whichever
part of the worker emits the record. Deliveries processed concurrently in one batch MUST NOT see
each other's values. Records written outside an attempt (`worker.started`, `worker.stopping`,
`worker.claim_failed`) MUST NOT have these members.

The worker SHALL write these records:

| When | `message` | `level` | Members besides the context |
|---|---|---|---|
| a delivery was claimed and its attempt starts | `delivery.claimed` | `INFO` | — |
| the attempt succeeded | `delivery.succeeded` | `INFO` | `http_status`, `duration_ms` |
| the attempt failed and a retry was scheduled | `delivery.retry_scheduled` | `INFO` | `error_code` (for example `http_503`, `timeout`), `delay_seconds`, `http_status` when a response was received |
| the attempt failed and the delivery was dead-lettered | `delivery.dead_lettered` | `INFO` | `reason` (the dead-letter reason), `error_code` when there is one, `http_status` when a response was received |
| the result could not be applied because the claim was lost | `delivery.lease_lost` | `WARNING` | — |
| the result could not be recorded (database failure) | `worker.finish_failed` | `WARNING` | — |
| an expired lease was recovered (written by the recovering worker) | `delivery.lease_expired` | `WARNING` | `delivery_id`, `event_id`, `attempt_number` of the abandoned attempt, `status` (`retry_scheduled` or `dead_letter`) |

Each claimed attempt MUST produce exactly one `delivery.claimed` record and at most one of
`delivery.succeeded`, `delivery.retry_scheduled`, `delivery.dead_lettered`, `delivery.lease_lost`
and `worker.finish_failed`. An outcome record MUST be written only after the result has been
recorded in the database.

#### Scenario: Successful attempt
- **GIVEN** a `pending` delivery `L` of event `V` to a destination that answers `200`
- **WHEN** the worker processes it
- **THEN** one record has `message` `delivery.claimed`, `delivery_id` `L`, `event_id` `V` and `attempt_number` `1`
- **AND** one later record has `message` `delivery.succeeded`, the same three members, `http_status` `200` and a numeric `duration_ms`
- **AND** `L` is `succeeded`

#### Scenario: Retry scheduled
- **GIVEN** a `pending` delivery `L` (`max_attempts` `5`) to a destination that answers `503`
- **WHEN** the worker processes it
- **THEN** one record has `message` `delivery.retry_scheduled`, `delivery_id` `L`, `attempt_number` `1`, `http_status` `503`, `error_code` `http_503` and a numeric `delay_seconds`

#### Scenario: Retry scheduled without a response
- **GIVEN** a `pending` delivery `L` (`max_attempts` `5`) to a destination that times out
- **WHEN** the worker processes it
- **THEN** the `delivery.retry_scheduled` record has `error_code` `timeout` and no `http_status` member

#### Scenario: Dead-lettered after the last attempt
- **GIVEN** a delivery `L` with `max_attempts` `2` whose first attempt failed, to a destination that answers `503`
- **WHEN** the worker processes its second attempt
- **THEN** one record has `message` `delivery.dead_lettered`, `delivery_id` `L`, `attempt_number` `2` and `reason` `max_attempts_exhausted`

#### Scenario: Later attempts carry their own number
- **GIVEN** a delivery `L` whose first attempt was answered `503` and whose retry is due, to a destination that now answers `200`
- **WHEN** the worker processes it again
- **THEN** the `delivery.claimed` and `delivery.succeeded` records of that attempt have `attempt_number` `2`

#### Scenario: Concurrent deliveries do not mix context
- **GIVEN** `WORKER_BATCH_SIZE` is `10` and ten due deliveries of ten different events, to destinations that answer `200` after different delays
- **WHEN** the worker processes them in one batch
- **THEN** there are ten `delivery.succeeded` records, one per delivery
- **AND** in every record the `event_id` is the event of that record's `delivery_id`

#### Scenario: Records outside an attempt have no delivery context
- **GIVEN** the worker processed a delivery and is idling again
- **WHEN** it is stopped
- **THEN** the `worker.stopping` record has no `delivery_id`, `event_id` or `attempt_number` member

#### Scenario: Lost claim
- **GIVEN** a worker claimed delivery `L` as attempt `1`
- **AND** before it finishes, `L`'s `attempt_count` becomes `2` (another claim took it over)
- **WHEN** the first worker finishes with a `200` response
- **THEN** one record has `message` `delivery.lease_lost`, `level` `WARNING`, `delivery_id` `L` and `attempt_number` `1`
- **AND** no `delivery.succeeded` record is written for that attempt

#### Scenario: Result could not be recorded
- **GIVEN** the worker sent attempt `1` of delivery `L` and the database is unreachable when the result is recorded
- **WHEN** the attempt is processed
- **THEN** one record has `message` `worker.finish_failed`, `level` `WARNING`, `delivery_id` `L` and `attempt_number` `1`
- **AND** no `delivery.succeeded` record is written for that attempt

#### Scenario: Expired lease recovered
- **GIVEN** delivery `L` of event `V` is `processing` as attempt `1` with an expired lease
- **WHEN** a worker runs its next claim
- **THEN** one record has `message` `delivery.lease_expired`, `level` `WARNING`, `delivery_id` `L`, `event_id` `V`, `attempt_number` `1` and `status` `retry_scheduled`

## MODIFIED Requirements

### Requirement: The worker never logs or stores secrets
Worker log records and stored attempts SHALL NOT contain the destination auth header value, the
destination URL, the event body or the request headers sent. Log records SHALL identify work by
delivery id, event id, attempt number and codes only.

#### Scenario: Nothing sensitive in logs
- **GIVEN** log capture at `DEBUG` level and a destination `https://hooks.example.com/t/url-token-777` with auth header value `dest-secret-123`
- **AND** an event with body `body-marker-555`
- **WHEN** the worker attempts deliveries to it that succeed, fail with `500`, and time out
- **THEN** no captured log record contains `dest-secret-123`, `url-token-777` or `body-marker-555`

#### Scenario: Records identify work by ids and codes
- **GIVEN** log capture at `DEBUG` level and a destination that answers `500`
- **WHEN** the worker attempts a delivery to it
- **THEN** every record about that attempt names it only through `delivery_id`, `event_id`, `attempt_number`, `http_status`, `duration_ms`, `error_code`, `reason`, `status`, `delay_seconds` and `error_type` members
