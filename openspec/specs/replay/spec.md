# replay Specification

## Purpose
Create a new delivery of a stored event to a chosen destination, so the operator can send it again without changing the event or its earlier deliveries.
## Requirements
### Requirement: Replay an event to a destination
`POST /api/v1/events/{event_id}/replay` SHALL create one new delivery of the stored event to the
destination named in the request body and respond `201` with that delivery in the delivery
representation (see the `deliveries` capability). The request body MUST be a JSON object with
exactly one member, `destination_id` (UUID). The new delivery MUST have a new `id`, `event_id`
equal to the event, `destination_id` equal to the requested destination, `status` `pending`,
`attempt_count` `0`, `is_replay` `true`, `next_attempt_at` equal to its `created_at` (it is due
immediately), `max_attempts` equal to the destination's `max_attempts` at the time of the request,
and `lease_expires_at`, `last_error_code`, `dead_letter_reason` and `completed_at` `null`. The
replay MUST be accepted whatever the state of the event's earlier deliveries, and whether the
event's ingest endpoint is `active`, `disabled` or `revoked`. All examples below assume a valid
admin key is sent unless stated otherwise.

#### Scenario: Replay a dead-lettered event
- **GIVEN** event `E` whose only delivery, to active destination `D` (`max_attempts` `3`), is `dead_letter`
- **WHEN** a client sends `POST /api/v1/events/E/replay` with body `{"destination_id": "D"}`
- **THEN** the response status is `201` with exactly the members of the delivery representation
- **AND** `event_id` is `E`, `destination_id` is `D`, `status` is `pending`, `attempt_count` is `0`, `max_attempts` is `3`, `is_replay` is `true`, `next_attempt_at` equals `created_at`, and `lease_expires_at`, `last_error_code`, `dead_letter_reason` and `completed_at` are `null`
- **AND** `id` differs from the id of the `dead_letter` delivery

#### Scenario: Replay is readable through the delivery routes
- **GIVEN** a replay `R` of event `E` to destination `D` was just created and the worker is not running
- **WHEN** a client sends `GET /api/v1/deliveries/R`, `GET /api/v1/deliveries?event_id=E` and `GET /api/v1/events/E`
- **THEN** the first response is `200` with `is_replay` `true`
- **AND** the delivery list contains `R` and the event's earlier delivery
- **AND** the event detail's `deliveries` lists the earlier delivery first and `R` last

#### Scenario: Max attempts is taken from the destination now
- **GIVEN** event `E` was delivered to destination `D` while `D` had `max_attempts` `5`, and `D` was then updated to `max_attempts` `2`
- **WHEN** a client replays `E` to `D`
- **THEN** the new delivery has `max_attempts` `2` and the earlier delivery still has `max_attempts` `5`

#### Scenario: Replay after a successful delivery
- **GIVEN** event `E` whose delivery to active destination `D` is `succeeded`
- **WHEN** a client sends `POST /api/v1/events/E/replay` with body `{"destination_id": "D"}`
- **THEN** the response status is `201` with a new `pending` delivery

#### Scenario: Event of a revoked endpoint can be replayed
- **GIVEN** event `E` was received on endpoint `P`, `P` was then revoked, and `D` is an active destination of the same project
- **WHEN** a client sends `POST /api/v1/events/E/replay` with body `{"destination_id": "D"}`
- **THEN** the response status is `201`

#### Scenario: Event that never had a delivery
- **GIVEN** event `E` was accepted while its endpoint had no linked destinations, and `D` is an active destination of the same project
- **WHEN** a client replays `E` to `D`
- **THEN** the response status is `201` and `GET /api/v1/events/E` lists exactly that one delivery

### Requirement: A replay never changes the event or its earlier deliveries
Replaying an event SHALL NOT modify the event or any existing delivery or attempt. The event's
stored body, content type, headers, query parameters and `received_at` MUST be byte-for-byte and
value-for-value the same after the replay as before it, and every earlier delivery of the event
MUST keep its `id`, `status`, `attempt_count`, `max_attempts`, `next_attempt_at`,
`last_error_code`, `dead_letter_reason`, `is_replay`, `updated_at` and `completed_at`, and all of
its attempts.

#### Scenario: Dead-lettered delivery stays dead-lettered
- **GIVEN** event `E` with a `dead_letter` delivery `L` to destination `D` (`dead_letter_reason` `max_attempts_exhausted`, three attempts)
- **WHEN** a client replays `E` to `D` and the worker delivers the replay successfully
- **THEN** `GET /api/v1/deliveries/L` returns the same representation as before the replay, including `status` `dead_letter`, `attempt_count` `3`, `updated_at` and `completed_at`
- **AND** `GET /api/v1/deliveries/L/attempts` returns the same three attempts

#### Scenario: Event is unchanged
- **GIVEN** event `E` with body `{ "b":1,  "a" :2 }`, `Content-Type: application/json` and stored headers and query parameters
- **WHEN** a client replays `E`
- **THEN** `GET /api/v1/events/E` returns the same `body`, `content_type`, `headers`, `query_params`, `body_size` and `received_at` as before
- **AND** `GET /api/v1/events/E/body` returns exactly the same bytes

#### Scenario: Earlier delivery that is still waiting is not touched
- **GIVEN** event `E` with a `retry_scheduled` delivery `L` to destination `D` (`attempt_count` `2`, `next_attempt_at` in the future)
- **WHEN** a client replays `E` to `D`
- **THEN** the response status is `201`
- **AND** `L` is still `retry_scheduled` with `attempt_count` `2` and the same `next_attempt_at`

### Requirement: The replay destination must be an active destination of the event's project
The destination of a replay MUST belong to the same project as the event's ingest endpoint and
MUST be `active`; it does not have to be linked to that endpoint. When `destination_id` matches no
destination, or matches a destination of another project, the response MUST be `422` problem+json
with an `errors` item whose `loc` is `["body", "destination_id"]`. When the destination is
`disabled` the response MUST be `409` problem+json whose `detail` says the destination is
disabled. In all these cases no delivery MUST be created. Once a request disabling a destination
has returned, no replay request MUST create a delivery for that destination until it is enabled
again.

#### Scenario: Destination not linked to the endpoint
- **GIVEN** event `E` received on endpoint `P`, and an active destination `D2` of the same project that was never linked to `P`
- **WHEN** a client sends `POST /api/v1/events/E/replay` with body `{"destination_id": "D2"}`
- **THEN** the response status is `201` with `destination_id` `D2` and `is_replay` `true`

#### Scenario: Destination unlinked after the event was received
- **GIVEN** event `E` was delivered to destination `D`, and `D` was then unlinked from the endpoint
- **WHEN** a client replays `E` to `D`
- **THEN** the response status is `201`

#### Scenario: Unknown destination
- **GIVEN** event `E` exists
- **WHEN** a client sends `POST /api/v1/events/E/replay` with body `{"destination_id": "6f1c3a7e-0000-4000-8000-000000000000"}` and no such destination exists
- **THEN** the response status is `422` with `Content-Type` `application/problem+json` and an `errors` item whose `loc` is `["body", "destination_id"]`
- **AND** no delivery is created for `E`

#### Scenario: Destination of another project
- **GIVEN** event `E` belongs to project `P` and destination `X` belongs to project `Q`
- **WHEN** a client sends `POST /api/v1/events/E/replay` with body `{"destination_id": "X"}`
- **THEN** the response status is `422` problem+json with an `errors` item whose `loc` is `["body", "destination_id"]`
- **AND** no delivery to `X` exists

#### Scenario: Disabled destination
- **GIVEN** event `E` with a `dead_letter` delivery to destination `D`, and `D` is `disabled`
- **WHEN** a client sends `POST /api/v1/events/E/replay` with body `{"destination_id": "D"}`
- **THEN** the response status is `409` problem+json with `title` `Conflict`, `status` `409`, a `detail` that mentions `disabled` and `instance` `/api/v1/events/E/replay`
- **AND** `GET /api/v1/deliveries?event_id=E` still returns only the `dead_letter` delivery

#### Scenario: Re-enabled destination accepts replays again
- **GIVEN** a replay of event `E` to disabled destination `D` was refused with `409`
- **WHEN** `D` is re-enabled and the client sends the same replay request
- **THEN** the response status is `201`

#### Scenario: Replay races with disabling the destination
- **GIVEN** event `E` and active destination `D`
- **AND** a request that disables `D` has started but not yet finished
- **WHEN** a client sends a replay of `E` to `D` at that moment
- **THEN** the replay is answered after the disable has finished, with `409`, and no delivery is created

### Requirement: Replay requests are validated
The replay route SHALL reject invalid requests with problem+json and create no delivery. A
malformed `event_id` MUST return `422` with an `errors` item whose `loc` ends with `"event_id"`. A
missing body, a body that is not a JSON object, a missing or malformed `destination_id`, or any
other body member MUST return `422` with an `errors` item whose `loc` points into the body. A
well-formed `event_id` that matches no event MUST return `404` problem+json, and this MUST be
checked before the destination: an unknown event with an unknown destination is `404`, not `422`.

#### Scenario: Unknown event
- **GIVEN** an active destination `D`
- **WHEN** a client sends `POST /api/v1/events/6f1c3a7e-0000-4000-8000-000000000000/replay` with body `{"destination_id": "D"}` and no such event exists
- **THEN** the response status is `404` problem+json
- **AND** no delivery to `D` exists

#### Scenario: Unknown event and unknown destination
- **WHEN** a client sends `POST /api/v1/events/6f1c3a7e-0000-4000-8000-000000000000/replay` with body `{"destination_id": "6f1c3a7e-0000-4000-8000-000000000001"}` and neither exists
- **THEN** the response status is `404` problem+json

#### Scenario: Malformed event id
- **WHEN** a client sends `POST /api/v1/events/not-a-uuid/replay` with body `{"destination_id": "D"}`
- **THEN** the response status is `422` problem+json with an `errors` item whose `loc` ends with `"event_id"`

#### Scenario: Missing destination id
- **GIVEN** event `E` exists
- **WHEN** a client sends `POST /api/v1/events/E/replay` with body `{}`, and again with no body at all
- **THEN** each response status is `422` problem+json; for `{}` an `errors` item has `loc` `["body", "destination_id"]`
- **AND** no delivery is created

#### Scenario: Malformed destination id
- **GIVEN** event `E` exists
- **WHEN** a client sends `POST /api/v1/events/E/replay` with body `{"destination_id": "not-a-uuid"}`
- **THEN** the response status is `422` problem+json with an `errors` item whose `loc` is `["body", "destination_id"]`

#### Scenario: Unknown body member
- **GIVEN** event `E` and active destination `D`
- **WHEN** a client sends `POST /api/v1/events/E/replay` with body `{"destination_id": "D", "body": "{\"edited\": true}"}`
- **THEN** the response status is `422` problem+json with an `errors` item whose `loc` is `["body", "body"]`
- **AND** no delivery is created

### Requirement: A replay is delivered through the normal worker path
A replay SHALL be sent only by the worker, under exactly the rules of any other delivery (see the
`delivery-dispatch` capability); the replay request itself MUST NOT contact the destination or
resolve its host. The worker MUST send the event's stored body byte-for-byte with the event's
stored content type to the destination's URL as it is when the attempt is made, with
`Idempotency-Key` and `X-Webhook-Observatory-Delivery-Id` equal to the **replay's** id (never the
id of an earlier delivery), `X-Webhook-Observatory-Event-Id` equal to the original event id and
`X-Webhook-Observatory-Attempt` starting at `1`. The destination URL MUST be validated before every
attempt of a replay, redirects MUST NOT be followed, and a failing replay MUST be retried,
dead-lettered, recovered after an expired lease and cancellable exactly like an automatic delivery.

#### Scenario: Fail, fix the destination, replay, succeed
- **GIVEN** destination `D` with URL `https://hooks.example.com/broken` that answers `500`, and event `E` whose delivery `L` to `D` ended `dead_letter` with reason `max_attempts_exhausted`
- **AND** `D`'s URL is then changed to `https://hooks.example.com/fixed`, which answers `200`
- **WHEN** a client replays `E` to `D` and the worker runs
- **THEN** exactly one request is sent to `https://hooks.example.com/fixed` and none to `https://hooks.example.com/broken`
- **AND** the replay becomes `succeeded` with `attempt_count` `1` and one attempt with `outcome` `success` and `http_status` `200`
- **AND** `L` is still `dead_letter` with its original attempts

#### Scenario: Original bytes, new idempotency key
- **GIVEN** event `E` with `Content-Type: application/json` and body `{ "b":1,  "a" :2 }`, an earlier delivery `L` to destination `D`, and a replay `R` of `E` to `D`
- **WHEN** the worker attempts `R`
- **THEN** `D` receives a `POST` whose body is byte-for-byte `{ "b":1,  "a" :2 }` with `Content-Type: application/json`
- **AND** `Idempotency-Key` and `X-Webhook-Observatory-Delivery-Id` equal `R`'s id and differ from `L`'s id, `X-Webhook-Observatory-Event-Id` equals `E`'s id and `X-Webhook-Observatory-Attempt` is `1`

#### Scenario: Binary body without content type
- **GIVEN** an event received with no `Content-Type` whose body is the bytes `00 FF FE 80 0A`
- **WHEN** the event is replayed and the worker attempts the replay
- **THEN** the destination receives exactly those 5 bytes and no `Content-Type` header

#### Scenario: Sender headers are not forwarded on a replay
- **GIVEN** an event received with headers `X-Request-Id: req_42` and `Authorization: Bearer abc123`
- **WHEN** the event is replayed and the worker attempts the replay
- **THEN** the destination request contains neither `X-Request-Id` nor `Authorization: Bearer abc123`

#### Scenario: The replay request does not contact the destination
- **GIVEN** event `E`, an active destination `D`, and the worker is not running
- **WHEN** a client replays `E` to `D`
- **THEN** the response status is `201`, no request has been sent to `D` and its host has not been resolved
- **AND** the delivery stays `pending` until a worker processes it

#### Scenario: Destination URL that became unsafe
- **GIVEN** destination `D` whose URL was valid when saved and whose host now resolves to `10.1.2.3`, and private destinations are not allowed
- **WHEN** a client replays event `E` to `D` and the worker runs
- **THEN** the replay response status is `201`
- **AND** no request is sent, and the replay becomes `dead_letter` with `dead_letter_reason` `destination_rejected`

#### Scenario: A failing replay is retried and dead-lettered
- **GIVEN** destination `D` with `max_attempts` `2` that always answers `503`
- **WHEN** a client replays event `E` to `D` and the worker runs until the replay is finished
- **THEN** `D` receives exactly two requests with the same `Idempotency-Key` and `X-Webhook-Observatory-Attempt` `1` and `2`
- **AND** the replay is `dead_letter` with `dead_letter_reason` `max_attempts_exhausted` and `attempt_count` `2`

#### Scenario: A replay can be cancelled
- **GIVEN** a `pending` replay `R` that no worker has claimed
- **WHEN** a client sends `POST /api/v1/deliveries/R/cancel`
- **THEN** the response status is `200` with `status` `cancelled` and `is_replay` `true`
- **AND** the worker never sends `R`

#### Scenario: Replay pauses when its destination is disabled afterwards
- **GIVEN** a `pending` replay `R` to destination `D` that no worker has claimed, and `D` is then disabled
- **WHEN** the worker runs an iteration
- **THEN** `R` stays `pending` with no attempts, and is sent once `D` is re-enabled

### Requirement: Every replay request creates its own delivery
Each accepted replay request SHALL create exactly one new delivery, independent of every other
delivery of the event. The system MUST NOT limit how many times an event is replayed, MUST NOT
treat a repeated request as a duplicate, and MUST accept a replay while another delivery of the
same event to the same destination is `pending`, `processing` or `retry_scheduled`. Each replay
MUST have its own id and therefore its own `Idempotency-Key`. Automatic deliveries are unaffected:
there is still at most one delivery with `is_replay` `false` per event and destination.

#### Scenario: Two replays of the same event to the same destination
- **GIVEN** event `E` with one automatic delivery to active destination `D`
- **WHEN** a client sends `POST /api/v1/events/E/replay` with body `{"destination_id": "D"}` twice
- **THEN** both responses are `201` with different delivery ids
- **AND** `GET /api/v1/deliveries?event_id=E` returns three deliveries: one with `is_replay` `false` and two with `is_replay` `true`

#### Scenario: Each replay is sent with its own idempotency key
- **GIVEN** two replays of event `E` to destination `D`, which answers `200`
- **WHEN** the worker runs until both are finished
- **THEN** `D` receives two requests with different `Idempotency-Key` values and the same `X-Webhook-Observatory-Event-Id`
- **AND** both replays are `succeeded`

#### Scenario: Concurrent replay requests
- **GIVEN** event `E` and active destination `D`
- **WHEN** five replay requests of `E` to `D` are sent concurrently
- **THEN** all five responses are `201` and five distinct deliveries with `is_replay` `true` exist

#### Scenario: Replay while an earlier delivery is in flight
- **GIVEN** event `E` whose delivery `L` to destination `D` is `processing`
- **WHEN** a client replays `E` to `D`
- **THEN** the response status is `201`
- **AND** `L` is still `processing` and its attempt's result is recorded normally when it finishes

#### Scenario: Replay to several destinations
- **GIVEN** event `E` and active destinations `D1` and `D2` of its project
- **WHEN** a client sends one replay request for `D1` and one for `D2`
- **THEN** each response is `201` and exactly one new delivery exists for each destination

### Requirement: Replay is admin-only and exposes no secrets
The replay route SHALL require the admin API key; without a valid key it MUST return `401`
problem+json and create no delivery. No replay response, whatever its status, SHALL contain the
destination's URL, its auth header value, the event's body or the event's headers, and the log
lines written while handling a replay request MUST NOT contain any of them.

#### Scenario: Unauthenticated replay
- **GIVEN** event `E` and active destination `D`
- **WHEN** a client sends `POST /api/v1/events/E/replay` with body `{"destination_id": "D"}` without an `Authorization` header, and again with a wrong key
- **THEN** each response status is `401` problem+json with `WWW-Authenticate: Bearer`
- **AND** no new delivery exists for `E`

#### Scenario: Replay responses expose no destination secrets or payload
- **GIVEN** destination `D` with URL `https://hooks.example.com/t/url-token-777` and auth header value `dest-secret-123`, and event `E` whose body contains `payload-marker-555`
- **WHEN** a client replays `E` to `D` (`201`), replays it again after disabling `D` (`409`), and replays it to an unknown destination (`422`)
- **THEN** none of the three response bodies contains `dest-secret-123`, `url-token-777` or `payload-marker-555`

#### Scenario: Replay is not logged with secrets
- **GIVEN** the same destination `D` and event `E`, with logging at `DEBUG`
- **WHEN** a client replays `E` to `D` and the worker delivers the replay
- **THEN** no log line written by the API or the worker contains `dest-secret-123`, `url-token-777` or `payload-marker-555`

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

