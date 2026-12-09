# data-retention Specification

## Purpose
The periodic cleanup the worker runs: which events it deletes by age and what it keeps because work is unfinished, how it behaves in batches, with several workers, on failure and on shutdown, and what it logs and counts.
## Requirements
### Requirement: Expired events without unfinished deliveries are deleted
When retention is enabled (`RETENTION_DAYS` is not `0`), the worker SHALL periodically delete every
event whose `received_at` is more than `RETENTION_DAYS` days before the database's current time
(an event exactly at that boundary is kept), unless the event has at least one delivery whose
status is `pending`, `processing` or `retry_scheduled`. An event whose deliveries are all
`succeeded`, `dead_letter` or `cancelled`, or that has no delivery, MUST be deleted. Deleting an
event MUST also delete all its deliveries (automatic and replays) and all their attempts, in the
same transaction. Events that are not expired, and events of other ages, MUST NOT be changed.
After deletion the event and its deliveries behave as ids that never existed: their detail routes
answer `404` problem+json and they are absent from every list.

#### Scenario: Old event with a successful delivery is deleted with its history
- **GIVEN** `RETENTION_DAYS` is `7` and event `E` received 8 days ago, whose delivery `L` is `succeeded` after two attempts
- **WHEN** a retention sweep runs
- **THEN** `GET /api/v1/events/E` and `GET /api/v1/deliveries/L` answer `404` problem+json
- **AND** no row of `deliveries` or `delivery_attempts` references `E` or `L`

#### Scenario: Recent event is kept
- **GIVEN** `RETENTION_DAYS` is `7` and event `E` received 6 days ago with a `succeeded` delivery
- **WHEN** a retention sweep runs
- **THEN** `GET /api/v1/events/E` answers `200` and its delivery and attempts are unchanged

#### Scenario: Boundary
- **GIVEN** `RETENTION_DAYS` is `7`, event `A` received 7 days and 1 minute ago and event `B` received 6 days and 23 hours ago, both without deliveries
- **WHEN** a retention sweep runs
- **THEN** `A` is deleted and `B` is kept

#### Scenario: Old event with a pending delivery is kept
- **GIVEN** `RETENTION_DAYS` is `7` and event `E` received 30 days ago with one `succeeded` delivery and one `pending` delivery
- **WHEN** a retention sweep runs
- **THEN** `E` and both deliveries are kept unchanged

#### Scenario: Each non-terminal status keeps the event
- **GIVEN** `RETENTION_DAYS` is `7` and three events received 30 days ago, each with one delivery: `processing`, `retry_scheduled` (to a disabled destination) and `pending`
- **WHEN** a retention sweep runs
- **THEN** all three events are kept

#### Scenario: Each terminal status lets the event go
- **GIVEN** `RETENTION_DAYS` is `7` and four events received 30 days ago: one with a `succeeded` delivery, one with a `dead_letter` delivery, one with a `cancelled` delivery, and one with no delivery
- **WHEN** a retention sweep runs
- **THEN** all four events are deleted

#### Scenario: Kept event goes once its work finishes
- **GIVEN** `RETENTION_DAYS` is `7` and event `E` received 30 days ago whose only delivery is `retry_scheduled`, so a sweep kept it
- **WHEN** a client cancels that delivery and the next retention sweep runs
- **THEN** `E` is deleted

#### Scenario: Endpoint status does not matter
- **GIVEN** `RETENTION_DAYS` is `7` and events received 30 days ago with no delivery on an `active`, a `disabled` and a `revoked` endpoint
- **WHEN** a retention sweep runs
- **THEN** all three events are deleted and the endpoints are unchanged

#### Scenario: Projects, endpoints and destinations are never deleted
- **GIVEN** a project with one endpoint and one destination whose only event, received 30 days ago, has a `succeeded` delivery
- **WHEN** a retention sweep with `RETENTION_DAYS` `7` deletes the event
- **THEN** the project, the endpoint and the destination still answer `200`

### Requirement: Retention can be disabled
When `RETENTION_DAYS` is `0`, the worker SHALL NOT delete any event, SHALL log one
`retention.disabled` record at `INFO` when it starts, and MUST deliver as usual.

#### Scenario: Disabled retention keeps everything
- **GIVEN** `RETENTION_DAYS` is `0` and an event received 400 days ago with a `succeeded` delivery
- **WHEN** the worker starts and runs for longer than one poll interval
- **THEN** the event still answers `200`
- **AND** one record has `message` `retention.disabled`
- **AND** no record has `message` `retention.completed`

### Requirement: Retention runs on a timer beside delivery dispatch
When retention is enabled, the worker SHALL run a retention sweep when it starts and then again
`RETENTION_INTERVAL_SECONDS` after the end of each sweep, for as long as it runs. A sweep MUST NOT
delay the claiming and sending of deliveries.

#### Scenario: Sweep at start-up
- **GIVEN** `RETENTION_DAYS` is `7`, `RETENTION_INTERVAL_SECONDS` is `3600`, and an event received 8 days ago without deliveries
- **WHEN** the worker starts
- **THEN** within a few seconds the event is deleted and one `retention.completed` record is written

#### Scenario: Deliveries flow while a sweep runs
- **GIVEN** retention is enabled with `RETENTION_BATCH_SIZE` `10` and 500 expired events without deliveries, and a due delivery to a destination that answers `200`
- **WHEN** the worker starts
- **THEN** the due delivery becomes `succeeded` without waiting for the sweep to finish
- **AND** all 500 expired events are eventually deleted

### Requirement: Retention deletes in bounded batches
A sweep SHALL delete expired events in successive transactions of at most `RETENTION_BATCH_SIZE`
events each, oldest first, committing each batch before starting the next, and SHALL end when a
batch finds fewer than `RETENTION_BATCH_SIZE` events to delete. Events deleted by a committed batch
MUST stay deleted even if a later batch of the same sweep fails.

#### Scenario: Several batches in one sweep
- **GIVEN** `RETENTION_BATCH_SIZE` is `2`, `RETENTION_DAYS` is `7`, and five events received 30 days ago without deliveries
- **WHEN** one retention sweep runs
- **THEN** all five events are deleted
- **AND** the sweep's `retention.completed` record has `deleted_count` `5`

#### Scenario: Oldest first
- **GIVEN** `RETENTION_BATCH_SIZE` is `2`, `RETENTION_DAYS` is `7`, and events received 10, 20 and 30 days ago without deliveries
- **WHEN** a single batch runs
- **THEN** the events received 30 and 20 days ago are deleted and the one received 10 days ago is still stored

#### Scenario: Earlier batches survive a failure
- **GIVEN** `RETENTION_BATCH_SIZE` is `2` and five expired events without deliveries
- **WHEN** the database becomes unreachable after the first batch committed
- **THEN** the two oldest events are deleted, the other three are still stored once the database is back
- **AND** one `retention.failed` record has `deleted_count` `2`

### Requirement: Concurrent sweeps share the work
Two or more workers sweeping at the same time SHALL each delete a disjoint set of events, without
waiting for each other, and together delete exactly the events a single sweep would have deleted.

#### Scenario: Two workers sweep at once
- **GIVEN** `RETENTION_BATCH_SIZE` is `5` and ten expired events without deliveries
- **WHEN** two batches start in two concurrent transactions before either commits
- **THEN** each batch deletes five different events and neither waits for the other
- **AND** afterwards no expired event is left

### Requirement: Retention failures do not stop the worker
When a sweep fails (for example, the database is unreachable), the worker SHALL log one
`retention.failed` record at `WARNING` with `error_type` (the exception's class name only) and
`deleted_count` (the events deleted by the batches that committed in that sweep), keep claiming and
delivering, and try again at the next interval.

#### Scenario: Database unavailable during a sweep
- **GIVEN** retention is enabled and the database is unreachable when a sweep starts
- **WHEN** the sweep runs
- **THEN** one record has `message` `retention.failed`, `level` `WARNING` and an `error_type`, and contains no host, user or password
- **AND** the worker keeps running, and once the database is reachable a due delivery becomes `succeeded` and the next sweep deletes the expired events

### Requirement: Retention stops cleanly on shutdown
On a stop request the worker SHALL let the batch in progress commit, start no further batch, stop
waiting for the next sweep at once, and exit as described in the `worker-process` capability.

#### Scenario: Stop during the wait between sweeps
- **GIVEN** retention is enabled with `RETENTION_INTERVAL_SECONDS` `3600` and the first sweep has finished
- **WHEN** a stop is requested
- **THEN** the worker loop returns within 1 second and `worker.stopping` is logged

#### Scenario: Stop during a sweep
- **GIVEN** `RETENTION_BATCH_SIZE` is `1` and 1,000 expired events without deliveries
- **WHEN** a stop is requested while the sweep is deleting
- **THEN** the worker loop returns within 1 second and some, but not all, of the events are deleted
- **AND** every event that is still stored still has all of its deliveries and attempts

### Requirement: Each sweep is logged and counted without data
Each sweep that finishes SHALL write one `retention.completed` record at `INFO` with
`deleted_count` (events deleted by that sweep, `0` included) and `duration_ms`. The worker SHALL add
the number of events deleted by each committed batch to `webhook_events_deleted_total` (see the
`metrics` capability). No retention record MUST contain an event id, a delivery id, a provider
event id, a header, a body or a URL.

#### Scenario: Completed sweep record
- **GIVEN** three expired events without deliveries
- **WHEN** a sweep runs
- **THEN** exactly one record has `message` `retention.completed`, `level` `INFO`, `deleted_count` `3` and a `duration_ms` number

#### Scenario: Nothing to delete
- **GIVEN** no expired event
- **WHEN** a sweep runs
- **THEN** one `retention.completed` record has `deleted_count` `0`

#### Scenario: Nothing sensitive in retention records
- **GIVEN** an expired event with body `payload-marker-555`, header `X-Event-Id: provider-id-999` and a `succeeded` delivery to `https://hook.example/path?key=url-marker-777`
- **WHEN** a sweep deletes it
- **THEN** no record written by the sweep contains the event id, the delivery id, `payload-marker-555`, `provider-id-999`, `url-marker-777` or `hook.example`

