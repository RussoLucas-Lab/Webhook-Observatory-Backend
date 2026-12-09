## ADDED Requirements

### Requirement: Deleted events are counted
The worker SHALL keep the counter `webhook_events_deleted_total`, with no labels, and MUST increase
it by the number of events each retention batch deleted, after that batch commits. Deliveries and
attempts removed with those events MUST NOT be counted. A batch that fails or rolls back MUST NOT
change it. The series MUST be present from process start with the value `0`, and the worker's
metrics port SHALL serve it.

#### Scenario: Deleted events increase the counter
- **GIVEN** three expired events without deliveries and one expired event with two `succeeded` deliveries
- **WHEN** a retention sweep deletes them
- **THEN** `webhook_events_deleted_total` increased by `4`

#### Scenario: Kept events are not counted
- **GIVEN** only expired events that have a `pending` delivery
- **WHEN** a retention sweep runs
- **THEN** `webhook_events_deleted_total` did not change

#### Scenario: Failed batch is not counted
- **GIVEN** expired events and a database that is unreachable
- **WHEN** a retention sweep runs and fails
- **THEN** `webhook_events_deleted_total` did not change

#### Scenario: Served by the worker from the start
- **GIVEN** the worker runs with `WORKER_METRICS_PORT=9100` and has not deleted anything
- **WHEN** a client sends `GET /metrics` to port `9100` of the worker
- **THEN** the body has `# TYPE webhook_events_deleted_total counter` and the sample `webhook_events_deleted_total 0.0`
