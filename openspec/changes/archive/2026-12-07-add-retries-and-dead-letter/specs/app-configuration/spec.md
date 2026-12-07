## ADDED Requirements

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
