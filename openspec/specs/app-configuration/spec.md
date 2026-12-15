# app-configuration Specification

## Purpose
How the API and the worker load, validate and protect their settings.
## Requirements
### Requirement: Configuration comes from the environment
The API and the worker SHALL read configuration from process environment variables and, when
present, from a `.env` file in the working directory. Process environment variables MUST take
precedence over `.env`. Unknown variables in the environment or `.env` MUST be ignored (so the
shared `.env.example` can list settings consumed by later changes).

#### Scenario: Environment overrides .env
- **GIVEN** `.env` sets `LOG_LEVEL=INFO` and the process environment sets `LOG_LEVEL=DEBUG`
- **WHEN** settings are loaded
- **THEN** the effective `LOG_LEVEL` is `DEBUG`

#### Scenario: Unknown variables are ignored
- **GIVEN** the environment contains `WORKER_BATCH_SIZE=10` and `SOME_UNRELATED_VAR=x` in addition to the required settings
- **WHEN** settings are loaded
- **THEN** loading succeeds

### Requirement: Required settings are validated at startup
`DATABASE_URL` SHALL be required and MUST use the `postgresql+asyncpg` scheme. `ADMIN_API_KEY` SHALL
be required and MUST be at least 32 characters long. `APP_ENV` MUST be one of `local`, `test`,
`production` (default `local`). `LOG_LEVEL` MUST be one of `DEBUG`, `INFO`, `WARNING`, `ERROR`
(default `INFO`). `PUBLIC_BASE_URL` (the externally reachable base URL used to build ingest URLs)
MUST be an absolute `http` or `https` URL with a host and without user info, query string or
fragment (default `http://localhost:8000`); a path prefix is allowed and a trailing slash is
ignored. `MAX_INGEST_BODY_BYTES` (the largest accepted ingest request body, in bytes) MUST be a
positive integer (default `1048576`, i.e. 1 MiB). `SECRETS_ENCRYPTION_KEY` (the key that encrypts
stored secrets) SHALL be required and MUST be a valid Fernet key (32 bytes, URL-safe base64
encoded). `ALLOW_PRIVATE_DESTINATIONS` MUST be a boolean (default `false`) and MUST NOT be `true`
when `APP_ENV` is `production`. `ALLOWED_DESTINATION_PORTS` MUST be a comma-separated list of
integers between 1 and 65535 (default `80,443,8080,8443`). If a required setting is missing or any
setting is invalid, the process MUST refuse to start and report which setting is wrong.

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
- **GIVEN** `ADMIN_API_KEY` is exactly 32 characters long and `DATABASE_URL` and `SECRETS_ENCRYPTION_KEY` are valid
- **WHEN** settings are loaded
- **THEN** loading succeeds

#### Scenario: Defaults applied
- **GIVEN** only `DATABASE_URL`, `ADMIN_API_KEY` and `SECRETS_ENCRYPTION_KEY` are set
- **WHEN** settings are loaded
- **THEN** `APP_ENV` is `local`, `LOG_LEVEL` is `INFO`, `CORS_ORIGINS` is empty, `WORKER_POLL_INTERVAL_SECONDS` is `1`, the health-check timeout is `2` seconds, `PUBLIC_BASE_URL` is `http://localhost:8000`, `MAX_INGEST_BODY_BYTES` is `1048576`, `ALLOW_PRIVATE_DESTINATIONS` is `false` and `ALLOWED_DESTINATION_PORTS` is `80, 443, 8080, 8443`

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

#### Scenario: Missing encryption key
- **GIVEN** `DATABASE_URL` and `ADMIN_API_KEY` are valid and `SECRETS_ENCRYPTION_KEY` is not set anywhere
- **WHEN** settings are loaded
- **THEN** loading fails with an error that names `SECRETS_ENCRYPTION_KEY`

#### Scenario: Invalid encryption key
- **GIVEN** `SECRETS_ENCRYPTION_KEY=change-me-fernet-key` (not a valid Fernet key)
- **WHEN** settings are loaded
- **THEN** loading fails with an error that names `SECRETS_ENCRYPTION_KEY`
- **AND** the error message does not contain `change-me-fernet-key`

#### Scenario: Private destinations refused in production
- **GIVEN** `APP_ENV=production` and `ALLOW_PRIVATE_DESTINATIONS=true`
- **WHEN** settings are loaded
- **THEN** loading fails with an error that names `ALLOW_PRIVATE_DESTINATIONS`

#### Scenario: Private destinations allowed locally
- **GIVEN** `APP_ENV=local` and `ALLOW_PRIVATE_DESTINATIONS=true`
- **WHEN** settings are loaded
- **THEN** loading succeeds and `ALLOW_PRIVATE_DESTINATIONS` is `true`

#### Scenario: Custom destination ports
- **GIVEN** `ALLOWED_DESTINATION_PORTS=443, 9000`
- **WHEN** settings are loaded
- **THEN** loading succeeds and the allowed ports are `443` and `9000`

#### Scenario: Invalid destination ports
- **GIVEN** `ALLOWED_DESTINATION_PORTS` is `0`, `70000` or `80,http`
- **WHEN** settings are loaded
- **THEN** loading fails with an error that names `ALLOWED_DESTINATION_PORTS`

### Requirement: Secret settings are never exposed
The system SHALL treat settings holding credentials (at least `DATABASE_URL` and
`TEST_DATABASE_URL`, which embed a password, `ADMIN_API_KEY` and `SECRETS_ENCRYPTION_KEY`) as
secrets: their values MUST NOT appear in the string representation of the settings object, in
validation error messages, in logs, or in any HTTP response.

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

#### Scenario: Settings repr hides the encryption key
- **GIVEN** `SECRETS_ENCRYPTION_KEY` is a valid Fernet key `K`
- **WHEN** the settings object is converted to a string or logged
- **THEN** the output does not contain `K`

### Requirement: CORS origins are configurable
`CORS_ORIGINS` SHALL be a comma-separated list of allowed origins, empty by default. When empty, the
API MUST NOT emit CORS headers. When set, the API MUST allow cross-origin requests only from the
listed origins.

#### Scenario: CORS disabled by default
- **GIVEN** `CORS_ORIGINS` is empty
- **WHEN** a browser sends `GET /health` with `Origin: http://localhost:5173`
- **THEN** the response has no `Access-Control-Allow-Origin` header

#### Scenario: Allowed origin
- **GIVEN** `CORS_ORIGINS=http://localhost:5173`
- **WHEN** a browser sends a preflight `OPTIONS /health` with `Origin: http://localhost:5173` and `Access-Control-Request-Method: GET`
- **THEN** the response includes `Access-Control-Allow-Origin: http://localhost:5173`

#### Scenario: Disallowed origin
- **GIVEN** `CORS_ORIGINS=http://localhost:5173`
- **WHEN** a browser sends `GET /health` with `Origin: http://evil.example`
- **THEN** the response has no `Access-Control-Allow-Origin` header

### Requirement: Example environment file is safe and complete
The repository SHALL include `.env.example` listing every setting the application reads, with fake
or local-only values, and MUST NOT include a real `.env` file under version control.

#### Scenario: Example file loads
- **GIVEN** a `.env` copied verbatim from `.env.example`
- **WHEN** settings are loaded inside the Compose `api` container
- **THEN** loading succeeds

#### Scenario: .env is ignored by git
- **WHEN** a developer creates `.env` at the repository root
- **THEN** `git status` does not list `.env` as an untracked file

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

### Requirement: Retry settings are validated
`RETRY_BASE_DELAY_SECONDS` MUST be a number greater than 0 (default `5`): it is the delay before
the first retry of a delivery, and it doubles with each further failed attempt. `RETRY_MAX_DELAY_SECONDS`
(the largest base delay between two attempts, and the most a destination's `Retry-After` can
postpone a delivery) MUST be a number that is at least `RETRY_BASE_DELAY_SECONDS` and at most
`86400` (default `900`). An invalid value MUST make the process refuse to start with an error that
names the setting.

#### Scenario: Retry defaults
- **GIVEN** only `DATABASE_URL`, `ADMIN_API_KEY` and `SECRETS_ENCRYPTION_KEY` are set
- **WHEN** settings are loaded
- **THEN** `RETRY_BASE_DELAY_SECONDS` is `5` and `RETRY_MAX_DELAY_SECONDS` is `900`

#### Scenario: Custom retry settings
- **GIVEN** `RETRY_BASE_DELAY_SECONDS=0.5` and `RETRY_MAX_DELAY_SECONDS=60`
- **WHEN** settings are loaded
- **THEN** loading succeeds with those values

#### Scenario: Invalid base delay
- **GIVEN** `RETRY_BASE_DELAY_SECONDS` is `0`, `-1` or `fast`
- **WHEN** settings are loaded
- **THEN** loading fails with an error that names `RETRY_BASE_DELAY_SECONDS`

#### Scenario: Maximum delay below the base delay
- **GIVEN** `RETRY_BASE_DELAY_SECONDS=30` and `RETRY_MAX_DELAY_SECONDS=10`
- **WHEN** settings are loaded
- **THEN** loading fails with an error that names `RETRY_MAX_DELAY_SECONDS`

#### Scenario: Maximum delay too large
- **GIVEN** `RETRY_MAX_DELAY_SECONDS=100000`
- **WHEN** settings are loaded
- **THEN** loading fails with an error that names `RETRY_MAX_DELAY_SECONDS`

#### Scenario: Example file retry values load
- **GIVEN** a `.env` copied verbatim from `.env.example`
- **WHEN** settings are loaded
- **THEN** loading succeeds with `RETRY_BASE_DELAY_SECONDS` `5` and `RETRY_MAX_DELAY_SECONDS` `900`

### Requirement: Worker metrics port is validated
`WORKER_METRICS_PORT` (the TCP port on which the worker serves its metrics) MUST be an integer that
is either `0` (metrics server disabled) or between `1024` and `65535` (default `9100`). An invalid
value MUST make the process refuse to start with an error that names `WORKER_METRICS_PORT`. The
API process reads the setting but does not use it. `.env.example` SHALL list it.

#### Scenario: Default port
- **GIVEN** `WORKER_METRICS_PORT` is not set
- **WHEN** settings are loaded
- **THEN** `WORKER_METRICS_PORT` is `9100`

#### Scenario: Disabled
- **GIVEN** `WORKER_METRICS_PORT=0`
- **WHEN** settings are loaded
- **THEN** loading succeeds and `WORKER_METRICS_PORT` is `0`

#### Scenario: Invalid port
- **GIVEN** `WORKER_METRICS_PORT` is `80`, `65536`, `-1` or `metrics`
- **WHEN** the API or the worker starts
- **THEN** startup fails with an error that names `WORKER_METRICS_PORT`

#### Scenario: Listed in the example file
- **WHEN** the developer reads `.env.example`
- **THEN** it has a `WORKER_METRICS_PORT` line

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

### Requirement: The request body limit is configurable
`MAX_REQUEST_BODY_BYTES` (the largest request body accepted outside ingest, in bytes) MUST be a
positive integer. It SHALL default to `65536` and is independent of `MAX_INGEST_BODY_BYTES`.

#### Scenario: Default
- **WHEN** `MAX_REQUEST_BODY_BYTES` is not set
- **THEN** its value is `65536`

#### Scenario: Invalid value
- **GIVEN** `MAX_REQUEST_BODY_BYTES` is `0`, `-1` or `64KB`
- **WHEN** the configuration is loaded
- **THEN** loading fails with an error that names `MAX_REQUEST_BODY_BYTES`

### Requirement: The read-only API key is optional and validated
`READONLY_API_KEY` SHALL be optional; absent or empty means that no read-only key exists. When set, it
MUST be at least 32 characters long and MUST differ from `ADMIN_API_KEY`. An invalid value MUST stop
the process at startup with an error that names `READONLY_API_KEY` and contains neither key. Its value
MUST be protected like the other secret settings (see "Secret settings are never exposed").

#### Scenario: Not set
- **GIVEN** `READONLY_API_KEY` is absent or empty and the required settings are valid
- **WHEN** settings are loaded
- **THEN** loading succeeds and no read-only key is configured

#### Scenario: Too short
- **GIVEN** `READONLY_API_KEY=short-key-123`
- **WHEN** settings are loaded
- **THEN** loading fails with an error that names `READONLY_API_KEY` and does not contain `short-key-123`

#### Scenario: Same as the admin key
- **GIVEN** `READONLY_API_KEY` and `ADMIN_API_KEY` have the same valid value `K`
- **WHEN** settings are loaded
- **THEN** loading fails with an error that names `READONLY_API_KEY` and does not contain `K`

#### Scenario: Hidden in the settings representation
- **GIVEN** `READONLY_API_KEY` is a valid key `R`
- **WHEN** the settings object is converted to a string or logged
- **THEN** the output does not contain `R`

### Requirement: Demo settings are validated
`DEMO_MODE` SHALL be a boolean (default `false`) and MUST NOT be `true` unless `READONLY_API_KEY` is
set. `CLIENT_IP_HEADER` SHALL be empty (the default) or a valid HTTP header name of at most 100
characters. `PORT` (the port the demo launcher listens on) MUST be an integer between 1 and 65535
(default `8000`). An invalid value MUST stop the process at startup with an error that names the
setting.

#### Scenario: Defaults
- **GIVEN** only the required settings are set
- **WHEN** settings are loaded
- **THEN** `DEMO_MODE` is `false`, `CLIENT_IP_HEADER` is empty and `PORT` is `8000`

#### Scenario: Demo mode without a read-only key
- **GIVEN** `DEMO_MODE=true` and `READONLY_API_KEY` is absent
- **WHEN** settings are loaded
- **THEN** loading fails with an error that names `DEMO_MODE`

#### Scenario: Invalid header name
- **GIVEN** `CLIENT_IP_HEADER` is `Client IP` or `X-IP:`
- **WHEN** settings are loaded
- **THEN** loading fails with an error that names `CLIENT_IP_HEADER`

#### Scenario: Invalid port
- **GIVEN** `PORT` is `0`, `70000` or `http`
- **WHEN** settings are loaded
- **THEN** loading fails with an error that names `PORT`

