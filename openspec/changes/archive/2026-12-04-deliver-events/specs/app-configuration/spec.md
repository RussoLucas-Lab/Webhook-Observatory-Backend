## ADDED Requirements

### Requirement: Worker delivery settings are validated
`WORKER_BATCH_SIZE` (the most deliveries a worker claims at once, and so sends concurrently) MUST be
an integer between 1 and 100 (default `10`). `LEASE_SECONDS` (how long a claim is owned before it
counts as expired) MUST be an integer of at least 45, so that it is longer than the longest
possible attempt (3 s DNS check + 30 s maximum destination timeout + margin) (default `60`). An
invalid value MUST make the process refuse to start with an error that names the setting.

#### Scenario: Worker defaults
- **GIVEN** only `DATABASE_URL`, `ADMIN_API_KEY` and `SECRETS_ENCRYPTION_KEY` are set
- **WHEN** settings are loaded
- **THEN** `WORKER_BATCH_SIZE` is `10` and `LEASE_SECONDS` is `60`

#### Scenario: Invalid batch size
- **GIVEN** `WORKER_BATCH_SIZE` is `0`, `101` or `ten`
- **WHEN** settings are loaded
- **THEN** loading fails with an error that names `WORKER_BATCH_SIZE`

#### Scenario: Lease too short
- **GIVEN** `LEASE_SECONDS=30`
- **WHEN** settings are loaded
- **THEN** loading fails with an error that names `LEASE_SECONDS`

#### Scenario: Custom worker settings
- **GIVEN** `WORKER_BATCH_SIZE=25` and `LEASE_SECONDS=90`
- **WHEN** settings are loaded
- **THEN** loading succeeds with those values
