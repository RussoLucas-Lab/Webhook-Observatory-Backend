## MODIFIED Requirements

### Requirement: Required settings are validated at startup
`DATABASE_URL` SHALL be required and MUST use the `postgresql+asyncpg` scheme. `ADMIN_API_KEY` SHALL
be required and MUST be at least 32 characters long. `APP_ENV` MUST be one of `local`, `test`,
`production` (default `local`). `LOG_LEVEL` MUST be one of `DEBUG`, `INFO`, `WARNING`, `ERROR`
(default `INFO`). If a required setting is missing or any setting is invalid, the process MUST
refuse to start and report which setting is wrong.

#### Scenario: Missing database URL
- **GIVEN** `DATABASE_URL` is not set anywhere
- **WHEN** the API or the worker starts
- **THEN** startup fails with an error that names `DATABASE_URL`

#### Scenario: Wrong database driver
- **GIVEN** `DATABASE_URL=postgresql://user:pw@db:5432/app` (sync driver)
- **WHEN** settings are loaded
- **THEN** loading fails with an error that names `DATABASE_URL`

#### Scenario: Invalid enum value
- **GIVEN** `APP_ENV=staging`
- **WHEN** settings are loaded
- **THEN** loading fails with an error that names `APP_ENV`

#### Scenario: Missing admin API key
- **GIVEN** `DATABASE_URL` is valid and `ADMIN_API_KEY` is not set anywhere
- **WHEN** settings are loaded
- **THEN** loading fails with an error that names `ADMIN_API_KEY`

#### Scenario: Admin API key too short
- **GIVEN** `ADMIN_API_KEY=short-key-123` (fewer than 32 characters)
- **WHEN** settings are loaded
- **THEN** loading fails with an error that names `ADMIN_API_KEY`
- **AND** the error message does not contain `short-key-123`

#### Scenario: Admin API key of minimum length
- **GIVEN** `ADMIN_API_KEY` is exactly 32 characters long and `DATABASE_URL` is valid
- **WHEN** settings are loaded
- **THEN** loading succeeds

#### Scenario: Defaults applied
- **GIVEN** only `DATABASE_URL` and `ADMIN_API_KEY` are set
- **WHEN** settings are loaded
- **THEN** `APP_ENV` is `local`, `LOG_LEVEL` is `INFO`, `CORS_ORIGINS` is empty, `WORKER_POLL_INTERVAL_SECONDS` is `1` and the health-check timeout is `2` seconds

### Requirement: Secret settings are never exposed
The system SHALL treat settings holding credentials (at least `DATABASE_URL` and
`TEST_DATABASE_URL`, which embed a password, and `ADMIN_API_KEY`) as secrets: their values MUST NOT
appear in the string representation of the settings object, in validation error messages, in logs,
or in any HTTP response.

#### Scenario: Settings repr hides the password
- **GIVEN** `DATABASE_URL=postgresql+asyncpg://user:hunter2@db:5432/app`
- **WHEN** the settings object is converted to a string or logged
- **THEN** the output does not contain `hunter2`

#### Scenario: Startup error hides the password
- **GIVEN** `DATABASE_URL=postgresql://user:hunter2@db:5432/app` (invalid scheme)
- **WHEN** settings loading fails
- **THEN** the error message names `DATABASE_URL` and does not contain `hunter2`

#### Scenario: Settings repr hides the admin API key
- **GIVEN** `ADMIN_API_KEY=admin-key-that-is-long-enough-0123456789`
- **WHEN** the settings object is converted to a string or logged
- **THEN** the output does not contain `admin-key-that-is-long-enough-0123456789`
