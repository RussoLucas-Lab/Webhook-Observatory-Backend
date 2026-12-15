## ADDED Requirements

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
