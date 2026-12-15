## ADDED Requirements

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
