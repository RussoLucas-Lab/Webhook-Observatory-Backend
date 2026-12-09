## ADDED Requirements

### Requirement: A replay racing with retention never reports a delivery that does not exist
A replay request that races with a retention sweep on the same expired event SHALL end in one of
exactly two outcomes: the replay answers `201` and the event, its earlier deliveries
and the new `pending` delivery are all kept (the sweep skips the event); or the sweep deletes the
event and the replay answers `404` problem+json, as for an unknown event, without creating a
delivery. A replay MUST NOT answer `201` for a delivery that is then deleted, and MUST NOT answer
`500` because the event was deleted.

#### Scenario: Replay in progress when the sweep runs
- **GIVEN** `RETENTION_DAYS` is `7`, event `E` received 30 days ago whose only delivery is `dead_letter`, and a replay of `E` to active destination `D` that has read `E` but not yet committed
- **WHEN** a retention sweep runs and then the replay commits
- **THEN** the replay answers `201` with delivery `R`
- **AND** `E`, its `dead_letter` delivery and `R` (`pending`) are all still stored after the sweep

#### Scenario: Sweep in progress when the replay arrives
- **GIVEN** `RETENTION_DAYS` is `7`, event `E` received 30 days ago whose only delivery is `dead_letter`, and a retention batch that has selected `E` but not yet committed
- **WHEN** a client sends `POST /api/v1/events/E/replay` with an active destination `D` and the batch then commits
- **THEN** the replay answers `404` problem+json
- **AND** no delivery references `E`

#### Scenario: Replay of a deleted event
- **GIVEN** event `E` was deleted by retention
- **WHEN** a client sends `POST /api/v1/events/E/replay` with an active destination
- **THEN** the response status is `404` problem+json
