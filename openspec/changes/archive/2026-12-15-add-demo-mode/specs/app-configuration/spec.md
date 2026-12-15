## ADDED Requirements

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
