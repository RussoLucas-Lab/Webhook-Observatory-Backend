## ADDED Requirements

### Requirement: Accepted events are queued for delivery
When `POST /ingest/{token}` accepts a webhook, the system SHALL create, atomically with the event,
exactly one delivery with status `pending`, `attempt_count` `0`, `is_replay` `false` and
`next_attempt_at` equal to the event's `received_at`, for each destination that is linked to the
endpoint and `active` at that moment. Destinations that are `disabled` or not linked MUST NOT get a
delivery. The `202` response MUST be sent only after the event and its deliveries are durably
stored, and either both are stored or neither is. The `202` response body MUST NOT change. Once a
request disabling a destination has returned, no ingest request MUST create a new delivery for that
destination.

#### Scenario: One delivery per active linked destination
- **GIVEN** an active endpoint `E` linked to active destinations `D1` and `D2` and to disabled destination `D3`, and destination `D4` of the same project not linked to `E`
- **WHEN** a sender posts a webhook to `E` and gets `202` with `event_id` `V`
- **THEN** `GET /api/v1/deliveries?event_id=V` returns exactly two deliveries, to `D1` and `D2`, both `pending` with `attempt_count` `0`

#### Scenario: No linked destinations
- **GIVEN** an active endpoint with no linked destinations
- **WHEN** a sender posts a webhook to it
- **THEN** the response status is `202` and no delivery is created for the event

#### Scenario: Event and deliveries are atomic
- **GIVEN** an active endpoint linked to an active destination
- **AND** storing the event's deliveries fails with a database error
- **WHEN** a sender posts a webhook to the endpoint
- **THEN** the response status is `5xx`
- **AND** neither the event nor any delivery is stored

#### Scenario: Disabled destination gets no new deliveries
- **GIVEN** an active endpoint linked to an active destination `D`
- **WHEN** `D` is disabled and, after that request returns, a sender posts a webhook to the endpoint
- **THEN** no delivery to `D` is created for that event

#### Scenario: Unlinked destination gets no new deliveries
- **GIVEN** an active endpoint `E` linked to an active destination `D`, which is then unlinked
- **WHEN** a sender posts a webhook to `E`
- **THEN** no delivery to `D` is created for that event
- **AND** deliveries to `D` created for earlier events are unchanged
