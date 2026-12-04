## MODIFIED Requirements

### Requirement: Required settings are validated at startup
`DATABASE_URL` SHALL be required and MUST use the `postgresql+asyncpg` scheme. `ADMIN_API_KEY` SHALL
be required and MUST be at least 32 characters long. `APP_ENV` MUST be one of `local`, `test`,
`production` (default `local`). `LOG_LEVEL` MUST be one of `DEBUG`, `INFO`, `WARNING`, `ERROR`
(default `INFO`). `PUBLIC_BASE_URL` (the externally reachable base URL used to build ingest URLs)
MUST be an absolute `http` or `https` URL with a host and without user info, query string or
fragment (default `http://localhost:8000`); a path prefix is allowed and a trailing slash is
ignored. `MAX_INGEST_BODY_BYTES` (the largest accepted ingest request body, in bytes) MUST be a
positive integer (default `1048576`, i.e. 1 MiB). If a required setting is missing or any setting is
invalid, the process MUST refuse to start and report which setting is wrong.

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
- **THEN** `APP_ENV` is `local`, `LOG_LEVEL` is `INFO`, `CORS_ORIGINS` is empty, `WORKER_POLL_INTERVAL_SECONDS` is `1`, the health-check timeout is `2` seconds, `PUBLIC_BASE_URL` is `http://localhost:8000` and `MAX_INGEST_BODY_BYTES` is `1048576`

#### Scenario: Public base URL with path prefix
- **GIVEN** `PUBLIC_BASE_URL=https://example.com/observatory/`
- **WHEN** settings are loaded
- **THEN** loading succeeds and the effective base URL is `https://example.com/observatory` (no trailing slash)

#### Scenario: Invalid public base URL
- **GIVEN** `PUBLIC_BASE_URL` is `ftp://example.com`, `localhost:8000` (no scheme), `https://user:pw@example.com` or `https://example.com/?x=1`
- **WHEN** settings are loaded
- **THEN** loading fails with an error that names `PUBLIC_BASE_URL`

#### Scenario: Invalid maximum body size
- **GIVEN** `MAX_INGEST_BODY_BYTES` is `0`, `-1` or `1MB`
- **WHEN** settings are loaded
- **THEN** loading fails with an error that names `MAX_INGEST_BODY_BYTES`
