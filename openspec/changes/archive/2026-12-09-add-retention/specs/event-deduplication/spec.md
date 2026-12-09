## MODIFIED Requirements

### Requirement: An id is remembered for as long as its event is stored
The system SHALL detect a duplicate of a stored event however much time has passed since that event
was received: there is no time window after which an id is accepted again while the event is
stored. Events stored before the endpoint had an `event_id_header` have no id and MUST NOT make any
later request a duplicate. Once an event has been deleted by retention (see the `data-retention`
capability), its id MUST NOT make any later request a duplicate: a request with that id is stored as
a new event.

#### Scenario: Duplicate long after the original
- **GIVEN** an active endpoint with token `T` and `event_id_header` `X-Event-Id`, and a stored event `V` with `external_event_id` `evt_123` whose `received_at` is 90 days ago
- **WHEN** a sender sends `POST /ingest/T` with `X-Event-Id: evt_123`
- **THEN** the response status is `200` with `event_id` `V`

#### Scenario: Events stored before the setting have no id
- **GIVEN** an active endpoint `E` with token `T` and no `event_id_header`, which accepted a request with header `X-Event-Id: evt_123` as event `V1`
- **WHEN** a client sets `event_id_header` `X-Event-Id` on `E` and the sender sends the same request again
- **THEN** the response status is `202` with a new `event_id` `V2` whose `external_event_id` is `evt_123`
- **AND** `V1` still has `external_event_id` `null`
- **AND** a third identical request gets `200` with `event_id` `V2`

#### Scenario: Id of a deleted event is accepted again
- **GIVEN** an active endpoint with token `T` and `event_id_header` `X-Event-Id`, and event `V` with `external_event_id` `evt_123` that retention has deleted
- **WHEN** a sender sends `POST /ingest/T` with `X-Event-Id: evt_123`
- **THEN** the response status is `202` with a new `event_id` different from `V`, and deliveries are created for it as for any new event
