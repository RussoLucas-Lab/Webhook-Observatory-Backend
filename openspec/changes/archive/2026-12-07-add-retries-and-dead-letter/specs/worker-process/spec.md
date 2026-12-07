## MODIFIED Requirements

### Requirement: Worker survives transient failures
The worker SHALL keep running when claiming or finishing deliveries fails (for example, when the
database is unreachable): it MUST log a warning without secrets, wait the poll interval and try
again. Deliveries MUST NOT be lost: a delivery that was not claimed keeps its status (`pending` or
`retry_scheduled`) and is claimed once the database is reachable again; a delivery whose result
could not be recorded stays `processing` until its lease expires and is then recovered and
attempted again (see "Expired leases are recovered" in the `delivery-dispatch` capability), so the
destination may receive it more than once.

#### Scenario: Database unavailable during a claim
- **GIVEN** the worker is running and the database becomes unreachable
- **WHEN** the next claim fails
- **THEN** the worker logs a `worker.claim_failed` warning and keeps running
- **AND** when the database is reachable again, due `pending` and `retry_scheduled` deliveries are claimed and delivered

#### Scenario: Database unavailable while recording a result
- **GIVEN** the worker sent attempt `1` of delivery `L` (`max_attempts` `5`) to a destination that answers `200`
- **AND** the database is unreachable when the result is recorded
- **WHEN** the database is reachable again and `L`'s lease has expired
- **THEN** the worker logged a `worker.finish_failed` warning and kept running
- **AND** attempt `1` is `abandoned`, the destination receives a second request with the same `Idempotency-Key`, and `L` becomes `succeeded` with `attempt_count` `2`
