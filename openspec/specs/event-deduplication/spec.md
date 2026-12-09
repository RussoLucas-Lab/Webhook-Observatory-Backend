# event-deduplication Specification

## Purpose
Let an ingest endpoint recognise a provider's resend of an event by the provider's own event id, so that it is stored and forwarded once, without ever dropping a request whose id is in doubt.
## Requirements
### Requirement: The provider's event id is read from the endpoint's event id header
When an ingest endpoint has an `event_id_header`, the system SHALL read the provider's event id of
each ingest request from the request header with that name, matched without regard to case. The id
is the header value with leading and trailing spaces and tabs removed; it is compared exactly and
is case-sensitive. A request has a usable id only when the header appears exactly once and the id
is 1 to 255 characters long. When the request has a usable id and is stored, the id MUST be stored
with the event as its `external_event_id`. A request without a usable id (header absent, empty or
blank value, header repeated, or id longer than 255 characters) MUST NOT be rejected for that
reason: it is stored as a new event with `external_event_id` `null`, exactly like a request to an
endpoint without `event_id_header`. An id sent in any other header, in the query string or in the
body MUST be ignored. The header itself is stored among the event's headers like any other header.

#### Scenario: Id stored with the event
- **GIVEN** an active endpoint with token `T` and `event_id_header` `X-Event-Id`
- **WHEN** a sender sends `POST /ingest/T` with header `X-Event-Id: evt_123` and gets `202` with `event_id` `V`
- **THEN** `GET /api/v1/events/V` returns `external_event_id` `evt_123`
- **AND** the event's `headers` contain `x-event-id` with value `evt_123`

#### Scenario: Header name is case-insensitive
- **GIVEN** an active endpoint with token `T` and `event_id_header` `Webhook-Id`
- **WHEN** a sender sends `POST /ingest/T` with header `webhook-id: msg_1`
- **THEN** the response status is `202` and the event's `external_event_id` is `msg_1`

#### Scenario: Surrounding whitespace is not part of the id
- **GIVEN** an active endpoint with token `T` and `event_id_header` `X-Event-Id`, which has stored an event with `external_event_id` `evt_123`
- **WHEN** a sender sends `POST /ingest/T` with the header value ` evt_123 ` (a space before and after)
- **THEN** the response status is `200` with `status` `duplicate`

#### Scenario: Ids are case-sensitive
- **GIVEN** an active endpoint with token `T` and `event_id_header` `X-Event-Id`, which has stored an event with `external_event_id` `evt_abc`
- **WHEN** a sender sends `POST /ingest/T` with header `X-Event-Id: EVT_ABC`
- **THEN** the response status is `202` and the new event's `external_event_id` is `EVT_ABC`

#### Scenario: Request without the header is stored
- **GIVEN** an active endpoint with token `T` and `event_id_header` `X-Event-Id`
- **WHEN** a sender sends the same `POST /ingest/T` request twice, without an `X-Event-Id` header
- **THEN** both responses are `202` with different `event_id` values
- **AND** both events have `external_event_id` `null`

#### Scenario: Empty or blank id is stored without an id
- **GIVEN** an active endpoint with token `T` and `event_id_header` `X-Event-Id`
- **WHEN** a sender sends `POST /ingest/T` twice with an empty `X-Event-Id` value and twice with a value of only spaces
- **THEN** all four responses are `202` with different `event_id` values and `external_event_id` `null`

#### Scenario: Repeated header is stored without an id
- **GIVEN** an active endpoint with token `T` and `event_id_header` `X-Event-Id`, which has stored an event with `external_event_id` `evt_1`
- **WHEN** a sender sends `POST /ingest/T` with two headers, `X-Event-Id: evt_1` and `X-Event-Id: evt_2`
- **THEN** the response status is `202` and the new event's `external_event_id` is `null`
- **AND** the event's `headers` contain `x-event-id` with value `evt_1, evt_2`

#### Scenario: Id of maximum length
- **GIVEN** an active endpoint with token `T` and `event_id_header` `X-Event-Id`
- **WHEN** a sender sends `POST /ingest/T` twice with the same `X-Event-Id` value of exactly 255 characters
- **THEN** the first response is `202` with that value as `external_event_id` and the second is `200` with `status` `duplicate`

#### Scenario: Id over the maximum length is stored without an id
- **GIVEN** an active endpoint with token `T` and `event_id_header` `X-Event-Id`
- **WHEN** a sender sends `POST /ingest/T` twice with the same `X-Event-Id` value of 256 characters
- **THEN** both responses are `202` with different `event_id` values and `external_event_id` `null`

#### Scenario: Id in another header is ignored
- **GIVEN** an active endpoint with token `T` and `event_id_header` `Webhook-Id`
- **WHEN** a sender sends `POST /ingest/T` twice with header `X-Event-Id: evt_1` and no `Webhook-Id` header
- **THEN** both responses are `202` and both events have `external_event_id` `null`

### Requirement: A repeated event id is answered as a duplicate and stored once
The system SHALL treat an ingest request as a duplicate when it has a usable id equal to the
`external_event_id` of an event already stored for the same endpoint. A duplicate MUST NOT create an
event and MUST NOT create any delivery, and it MUST NOT modify the stored event or its deliveries.
The response to a duplicate SHALL be `200` with a JSON body with exactly the members `event_id`
(UUID of the event already stored), `status` (the string `duplicate`) and `received_at` (the stored
event's `received_at`, ISO 8601 with UTC offset). The request's body, content type, query string and
other headers are not compared: the event stored first is kept as it is, even when the duplicate
carries a different body. The `200` MUST be sent only when the event it names is durably stored.
A request whose id was only seen in requests that were rejected or failed (`401`, `404`, `413`,
`5xx`) is not a duplicate: nothing was stored for them.

#### Scenario: Second request with the same id
- **GIVEN** an active endpoint with token `T` and `event_id_header` `X-Event-Id`
- **AND** a sender sent `POST /ingest/T` with `X-Event-Id: evt_123` and got `202` with `event_id` `V` and `received_at` `R`
- **WHEN** the sender sends the same request again
- **THEN** the response status is `200` with `Content-Type: application/json` and keys exactly `event_id`, `status`, `received_at`
- **AND** `event_id` is `V`, `status` is `duplicate` and `received_at` is `R`
- **AND** `GET /api/v1/events?endpoint_id=…` returns exactly one item

#### Scenario: Duplicate creates no delivery
- **GIVEN** an active endpoint with token `T` and `event_id_header` `X-Event-Id`, linked to an active destination `D`
- **AND** a sender sent `POST /ingest/T` with `X-Event-Id: evt_123` and got `202` with `event_id` `V`
- **WHEN** the sender sends the same request two more times
- **THEN** both responses are `200` with `event_id` `V`
- **AND** `GET /api/v1/deliveries?event_id=V` returns exactly one delivery, to `D`, and no other delivery exists

#### Scenario: First event wins when the body differs
- **GIVEN** an active endpoint with token `T` and `event_id_header` `X-Event-Id`
- **AND** a sender sent `POST /ingest/T` with `X-Event-Id: evt_123` and body `{"amount":10}` and got `202` with `event_id` `V`
- **WHEN** a sender sends `POST /ingest/T` with `X-Event-Id: evt_123`, `Content-Type: text/plain` and body `changed`
- **THEN** the response status is `200` with `event_id` `V`
- **AND** `GET /api/v1/events/V/body` still returns exactly `{"amount":10}`

#### Scenario: Different ids are different events
- **GIVEN** an active endpoint with token `T` and `event_id_header` `X-Event-Id`
- **WHEN** a sender sends the same body twice, with `X-Event-Id: evt_1` and with `X-Event-Id: evt_2`
- **THEN** both responses are `202` with different `event_id` values

#### Scenario: Duplicate of an event whose delivery failed
- **GIVEN** an event `V` with `external_event_id` `evt_123` whose only delivery is `dead_letter`
- **WHEN** a sender sends `POST /ingest/T` with `X-Event-Id: evt_123`
- **THEN** the response status is `200` with `event_id` `V` and the delivery is still `dead_letter`, with no new delivery

#### Scenario: Retry after a failed request is stored
- **GIVEN** an active endpoint with token `T` and `event_id_header` `X-Event-Id`
- **AND** a `POST /ingest/T` with `X-Event-Id: evt_123` failed with `5xx` because the database rejected the write, and stored nothing
- **WHEN** the sender sends the same request again
- **THEN** the response status is `202` and the event has `external_event_id` `evt_123`

### Requirement: Event ids are unique per endpoint
The system SHALL compare event ids only among the events of the same endpoint. The same id received
on two different endpoints, of the same project or not, MUST be stored as two events, and a
duplicate response MUST never name an event of another endpoint. Among the stored events of one
endpoint, no two MUST ever have the same non-null `external_event_id`.

#### Scenario: Same id on two endpoints
- **GIVEN** active endpoints `E1` (token `T1`) and `E2` (token `T2`) of the same project, both with `event_id_header` `X-Event-Id`
- **WHEN** a sender sends `POST /ingest/T1` and `POST /ingest/T2`, both with `X-Event-Id: evt_123`
- **THEN** both responses are `202` with different `event_id` values
- **AND** each event has `external_event_id` `evt_123` and its own `endpoint_id`

#### Scenario: Duplicate names the event of its own endpoint
- **GIVEN** the two events of the previous scenario, `V1` on `E1` and `V2` on `E2`
- **WHEN** a sender sends `POST /ingest/T2` with `X-Event-Id: evt_123` again
- **THEN** the response status is `200` with `event_id` `V2`

### Requirement: Concurrent requests with the same id store exactly one event
The system SHALL store exactly one event, and create its deliveries exactly once, when several
ingest requests with the same usable id for the same endpoint are processed at the same time. Exactly one
of those requests MUST get `202`; every other one MUST get the `200` duplicate response naming that
same event, and only after that event is durably stored. If the request that was storing the event
fails and stores nothing, one of the others MUST store it instead. Requests with different ids, or
without an id, MUST NOT wait for each other.

#### Scenario: Simultaneous requests
- **GIVEN** an active endpoint with token `T` and `event_id_header` `X-Event-Id`, linked to an active destination `D`
- **WHEN** 10 senders send `POST /ingest/T` with `X-Event-Id: evt_123` at the same time
- **THEN** exactly one response is `202` and the other nine are `200` with `status` `duplicate`
- **AND** all ten responses carry the same `event_id`
- **AND** exactly one event and exactly one delivery to `D` exist

#### Scenario: Duplicate waits for the first request to commit
- **GIVEN** an active endpoint with token `T` and `event_id_header` `X-Event-Id`
- **AND** an event with `external_event_id` `evt_123` is being stored for that endpoint in a transaction that has not committed yet
- **WHEN** a sender sends `POST /ingest/T` with `X-Event-Id: evt_123`
- **THEN** the request gets no response while that transaction is open
- **AND** once it commits the response is `200` with `status` `duplicate` and the `event_id` of the committed event

#### Scenario: First request fails
- **GIVEN** the situation of the previous scenario
- **WHEN** the open transaction is rolled back instead of committed
- **THEN** the waiting request's response is `202` and its event is the only one with `external_event_id` `evt_123`

### Requirement: The duplicate check comes after the token, size and signature checks
The system SHALL decide whether a request is a duplicate only after the checks defined by the
`event-capture` and `signature-verification` capabilities have passed, in this order: token (`404`),
size limit (`413`), signature (`401`). A request that fails any of them MUST get exactly the
response it would get without deduplication, byte-identical whether or not its id is already stored,
so that a sender who does not hold a valid token and, where required, a valid signature cannot learn
whether an id is known. A method other than `POST` MUST get `405` regardless of any id.

#### Scenario: Known id on a disabled or revoked endpoint
- **GIVEN** endpoint `E` with token `T` and `event_id_header` `X-Event-Id` has stored an event with `external_event_id` `evt_123` and was then disabled
- **WHEN** a sender sends `POST /ingest/T` with `X-Event-Id: evt_123`, with `X-Event-Id: evt_999` and with no `X-Event-Id`
- **THEN** all three responses are `404` problem+json with byte-identical bodies
- **AND** the same holds after `E` is revoked

#### Scenario: Oversized request with a known id
- **GIVEN** `MAX_INGEST_BODY_BYTES` is `1024` and an active endpoint with token `T` and `event_id_header` `X-Event-Id` that has stored an event with `external_event_id` `evt_123`
- **WHEN** a sender sends `POST /ingest/T` with `X-Event-Id: evt_123` and a 2048-byte body
- **THEN** the response status is `413` problem+json, not `200`

#### Scenario: Unsigned request with a known id
- **GIVEN** an active endpoint with token `T`, signature secret `S` and `event_id_header` `X-Event-Id`
- **AND** a validly signed request with `X-Event-Id: evt_123` was accepted with `202`
- **WHEN** a sender sends `POST /ingest/T` with `X-Event-Id: evt_123`, once without a signature and once with a wrong signature
- **THEN** both responses are `401` problem+json, byte-identical to the `401` for the same requests with `X-Event-Id: evt_999`

#### Scenario: Signed duplicate
- **GIVEN** the endpoint and the accepted event `V` of the previous scenario
- **WHEN** the sender sends the validly signed request with `X-Event-Id: evt_123` again
- **THEN** the response status is `200` with `status` `duplicate` and `event_id` `V`

#### Scenario: Other method with a known id
- **GIVEN** an active endpoint with token `T` and `event_id_header` `X-Event-Id` that has stored an event with `external_event_id` `evt_123`
- **WHEN** a sender sends `GET /ingest/T` with `X-Event-Id: evt_123`
- **THEN** the response status is `405` problem+json

### Requirement: Endpoints without an event id header are not deduplicated
When an ingest endpoint has no `event_id_header`, the system SHALL NOT detect duplicates: every
accepted request is stored as a new event with `external_event_id` `null`, whatever headers it
carries, exactly as defined by the `event-capture` capability.

#### Scenario: Id-like header on an endpoint without the setting
- **GIVEN** an active endpoint with token `T` and `event_id_header` `null`
- **WHEN** a sender sends `POST /ingest/T` twice with header `X-Event-Id: evt_123`
- **THEN** both responses are `202` with different `event_id` values
- **AND** both events have `external_event_id` `null` and `headers` containing `x-event-id` `evt_123`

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

### Requirement: Changes to the event id header apply to every later request
An ingest request SHALL be judged by the `event_id_header` the endpoint has at the moment its event
is stored. Once a request that sets, changes or clears `event_id_header` has returned, every ingest
request stored afterwards MUST use the new setting only, including requests whose token had already
been looked up or whose body was still being received. Changing or clearing the setting MUST NOT
modify, remove or merge stored events: each keeps the `external_event_id` it was stored with. Ids
read through different header names over time share one set per endpoint: after the setting is set
again, a request whose id equals a stored `external_event_id` of that endpoint is a duplicate,
whichever header carried the stored one.

#### Scenario: Setting the header turns deduplication on
- **GIVEN** an active endpoint `E` with token `T` and no `event_id_header`
- **WHEN** a client sends `PATCH /api/v1/endpoints/E` with `{"event_id_header": "X-Event-Id"}` and a sender then sends `POST /ingest/T` twice with `X-Event-Id: evt_1`
- **THEN** the first response is `202` and the second is `200` with `status` `duplicate`

#### Scenario: Clearing the header turns deduplication off
- **GIVEN** an active endpoint `E` with token `T` and `event_id_header` `X-Event-Id`, which has stored event `V` with `external_event_id` `evt_1`
- **WHEN** a client sends `PATCH /api/v1/endpoints/E` with `{"event_id_header": null}` and a sender then sends `POST /ingest/T` with `X-Event-Id: evt_1`
- **THEN** the response status is `202` with a new `event_id` whose `external_event_id` is `null`
- **AND** `V` still has `external_event_id` `evt_1`

#### Scenario: Changing the header name
- **GIVEN** an active endpoint `E` with token `T` and `event_id_header` `X-Event-Id`
- **WHEN** a client changes `event_id_header` to `Webhook-Id` and a sender sends `POST /ingest/T` twice with only `X-Event-Id: evt_1`, then twice with `Webhook-Id: msg_1`
- **THEN** the first two responses are `202` with `external_event_id` `null`
- **AND** the third is `202` with `external_event_id` `msg_1` and the fourth is `200` with `status` `duplicate`

#### Scenario: Stored ids still count after the header is set again
- **GIVEN** an active endpoint `E` with token `T` that stored event `V` with `external_event_id` `evt_1` while `event_id_header` was `X-Event-Id`, and whose `event_id_header` was then cleared
- **WHEN** a client sets `event_id_header` `Webhook-Id` on `E` and a sender sends `POST /ingest/T` with `Webhook-Id: evt_1`
- **THEN** the response status is `200` with `event_id` `V`

#### Scenario: Header set while the body is being received
- **GIVEN** an active endpoint `E` with token `T` and no `event_id_header`
- **AND** a sender has started `POST /ingest/T` with `X-Event-Id: evt_1` and the token has been looked up, but the body is not complete
- **WHEN** a client sets `event_id_header` `X-Event-Id` on `E` and then the sender completes the body
- **THEN** the ingest response status is `202` and the stored event's `external_event_id` is `evt_1`

### Requirement: Replay is not affected by deduplication
Replaying a stored event SHALL work exactly as defined by the `replay` capability whether or not the
event has an `external_event_id` and whatever the endpoint's `event_id_header` is: a replay creates a
delivery, never an event, and MUST never be treated as a duplicate. A duplicate ingest request MUST
NOT create a replay.

#### Scenario: Replaying an event that has an external id
- **GIVEN** an event `V` with `external_event_id` `evt_123` and an active destination `D` of the same project
- **WHEN** a client sends `POST /api/v1/events/V/replay` with `{"destination_id": "D"}` twice
- **THEN** both responses are `201` with different delivery ids
- **AND** `V` is unchanged and still the only event with `external_event_id` `evt_123`

#### Scenario: Duplicate after a replay
- **GIVEN** the event `V` of the previous scenario, replayed once
- **WHEN** a sender sends `POST /ingest/T` with `X-Event-Id: evt_123`
- **THEN** the response status is `200` with `event_id` `V` and no delivery is created

### Requirement: The duplicate response exposes nothing but the stored event's id and time
The `200` duplicate response SHALL NOT contain the ingest token, the id the request carried, any
header value, any part of the stored or received body, or any signature value, and it MUST NOT
differ between endpoints with and without a signature secret. A duplicate MAY be logged with the
endpoint id and the stored event's id only; no log record emitted by the API process MUST contain
the token, the signature or the body of a duplicate request.

#### Scenario: Duplicate response does not echo the request
- **GIVEN** an active endpoint with token `T` and `event_id_header` `X-Event-Id` that has stored an event with body `first-body` and `external_event_id` `evt_s3cr3t_123`
- **WHEN** a sender sends `POST /ingest/T` with `X-Event-Id: evt_s3cr3t_123` and body `second-body`
- **THEN** the `200` response body and headers contain none of `T`, `evt_s3cr3t_123`, `first-body` or `second-body`

#### Scenario: Duplicate is logged without request data
- **GIVEN** log capture at `DEBUG` level, including the HTTP access log
- **AND** an active endpoint `E` with token `T`, signature secret `S` and `event_id_header` `X-Event-Id` that has stored event `V`
- **WHEN** a sender sends a validly signed duplicate of `V` with body `dup-body-xyz`
- **THEN** one captured log record names the endpoint id `E` and the event id `V`
- **AND** no captured log record contains `T`, the signature value or `dup-body-xyz`

