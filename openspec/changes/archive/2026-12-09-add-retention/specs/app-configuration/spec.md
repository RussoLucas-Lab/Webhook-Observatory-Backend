## ADDED Requirements

### Requirement: Retention settings are validated
`RETENTION_DAYS` (the age in days after which an event is deleted) MUST be an integer that is
either `0` (retention disabled) or between `1` and `3650` (default `7`).
`RETENTION_INTERVAL_SECONDS` (the wait between the end of one retention sweep and the start of the
next) MUST be an integer between `60` and `86400` (default `3600`). `RETENTION_BATCH_SIZE` (the most
events deleted per transaction) MUST be an integer between `1` and `10000` (default `500`). An
invalid value MUST make the process refuse to start with an error that names the setting. The API
process reads these settings but does not use them. `.env.example` SHALL list all three and MUST NOT
list `DEFAULT_RETENTION_DAYS`.

#### Scenario: Retention defaults
- **GIVEN** only `DATABASE_URL`, `ADMIN_API_KEY` and `SECRETS_ENCRYPTION_KEY` are set
- **WHEN** settings are loaded
- **THEN** `RETENTION_DAYS` is `7`, `RETENTION_INTERVAL_SECONDS` is `3600` and `RETENTION_BATCH_SIZE` is `500`

#### Scenario: Retention disabled
- **GIVEN** `RETENTION_DAYS=0`
- **WHEN** settings are loaded
- **THEN** loading succeeds and `RETENTION_DAYS` is `0`

#### Scenario: Custom retention settings
- **GIVEN** `RETENTION_DAYS=30`, `RETENTION_INTERVAL_SECONDS=60` and `RETENTION_BATCH_SIZE=10000`
- **WHEN** settings are loaded
- **THEN** loading succeeds with those values

#### Scenario: Invalid retention days
- **GIVEN** `RETENTION_DAYS` is `-1`, `3651` or `week`
- **WHEN** the API or the worker starts
- **THEN** startup fails with an error that names `RETENTION_DAYS`

#### Scenario: Invalid retention interval
- **GIVEN** `RETENTION_INTERVAL_SECONDS` is `59`, `86401` or `hourly`
- **WHEN** the API or the worker starts
- **THEN** startup fails with an error that names `RETENTION_INTERVAL_SECONDS`

#### Scenario: Invalid retention batch size
- **GIVEN** `RETENTION_BATCH_SIZE` is `0`, `10001` or `many`
- **WHEN** the API or the worker starts
- **THEN** startup fails with an error that names `RETENTION_BATCH_SIZE`

#### Scenario: Listed in the example file
- **WHEN** the developer reads `.env.example`
- **THEN** it has `RETENTION_DAYS`, `RETENTION_INTERVAL_SECONDS` and `RETENTION_BATCH_SIZE` lines and no `DEFAULT_RETENTION_DAYS` line
- **AND** a `.env` copied verbatim from it loads with `RETENTION_DAYS` `7`
