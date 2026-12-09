## ADDED Requirements

### Requirement: Every ingest request is logged with its outcome
The API SHALL write exactly one outcome record for every request handled by the ingest route
(`POST /ingest/{token}` and anything below an ingest URL), in the format of the `structured-logging`
capability, with the request's `request_id`:

| Response | `message` | `level` | Members besides `request_id` |
|---|---|---|---|
| `202` accepted | `ingest.accepted` | `INFO` | `endpoint_id`, `event_id` (the new event) |
| `200` duplicate | `ingest.duplicate` | `INFO` | `endpoint_id`, `event_id` (the stored event) |
| `404` unknown, disabled or revoked token, or a path below an ingest URL | `ingest.rejected` | `INFO` | `reason` `not_found` |
| `413` body over the limit | `ingest.rejected` | `INFO` | `endpoint_id`, `reason` `too_large` |
| `401` signature missing, repeated or wrong | `ingest.signature_rejected` | `INFO` | `endpoint_id`, `reason` (`missing`, `repeated` or `mismatch`) |
| `500` stored signature secret unreadable | `ingest.signature_secret_unreadable` | `ERROR` | `endpoint_id` |

A request that the router answers before it reaches the route (`405` for a method other than
`POST`) writes no outcome record, and a request that fails unexpectedly writes
`request.unhandled_error` (see the `structured-logging` capability) instead of an outcome record.
`ingest.accepted` MUST be written only after the event is durably stored. When the endpoint has an
`event_id_header` and the request's id is unusable, the API SHALL additionally write
`ingest.event_id_unusable` (`INFO`) with `endpoint_id` and `reason` (`repeated` or `too_long`), as
before. An ingest record MUST NOT contain the token, the query string, any header value, the
provider's event id, the signature or any part of the body; an `ingest.rejected` record with reason
`not_found` MUST NOT contain an `endpoint_id`, so the log line for an unknown token and for a
disabled or revoked one have the same members.

#### Scenario: Accepted request is logged
- **GIVEN** an active endpoint `E` with token `T`
- **WHEN** a sender sends `POST /ingest/T` and gets `202` with `event_id` `V`
- **THEN** exactly one record has `message` `ingest.accepted`, `level` `INFO`, `endpoint_id` `E` and `event_id` `V`
- **AND** `GET /api/v1/events/V` returns the event

#### Scenario: Unknown, disabled and revoked tokens are logged alike
- **GIVEN** an endpoint with token `T` that is `disabled` and another with token `U` that is `revoked`
- **WHEN** a sender sends `POST /ingest/T`, `POST /ingest/U` and `POST /ingest/unknown-token-xyz`
- **THEN** three records have `message` `ingest.rejected`, `level` `INFO` and `reason` `not_found`
- **AND** none of them has an `endpoint_id` member
- **AND** no written line contains `T`, `U` or `unknown-token-xyz`

#### Scenario: Path below an ingest URL is logged as not found
- **GIVEN** an active endpoint with token `T`
- **WHEN** a sender sends `POST /ingest/T/`
- **THEN** one record has `message` `ingest.rejected` and `reason` `not_found`
- **AND** no written line contains `T`

#### Scenario: Oversized body is logged
- **GIVEN** `MAX_INGEST_BODY_BYTES` is `1024` and an active endpoint `E` with token `T`
- **WHEN** a sender sends `POST /ingest/T` with a 2048-byte body
- **THEN** one record has `message` `ingest.rejected`, `endpoint_id` `E` and `reason` `too_large`
- **AND** no record with `message` `ingest.accepted` is written

#### Scenario: Rejected signature is logged with a reason code
- **GIVEN** an active endpoint `E` with token `T` and a signature secret
- **WHEN** a sender sends `POST /ingest/T` with `X-Signature: sha256=deadbeef`
- **THEN** exactly one outcome record is written, with `message` `ingest.signature_rejected`, `level` `INFO`, `endpoint_id` `E` and `reason` `mismatch`
- **AND** no written line contains `deadbeef`

#### Scenario: Unreadable signature secret is logged as an error
- **GIVEN** an active endpoint `E` with token `T` whose stored signature secret cannot be decrypted
- **WHEN** a sender sends `POST /ingest/T`
- **THEN** the response is `500` problem+json
- **AND** one record has `message` `ingest.signature_secret_unreadable`, `level` `ERROR` and `endpoint_id` `E`

#### Scenario: Duplicate is logged with the stored event
- **GIVEN** an active endpoint `E` with token `T`, `event_id_header` `X-Event-Id` and a stored event `V` with id `evt_123`
- **WHEN** a sender sends `POST /ingest/T` with `X-Event-Id: evt_123`
- **THEN** exactly one outcome record is written, with `message` `ingest.duplicate`, `endpoint_id` `E` and `event_id` `V`
- **AND** no written line contains `evt_123`

#### Scenario: Unusable event id is logged and the event is accepted
- **GIVEN** an active endpoint `E` with token `T` and `event_id_header` `X-Event-Id`
- **WHEN** a sender sends `POST /ingest/T` with two `X-Event-Id` headers, `evt_1` and `evt_2`
- **THEN** one record has `message` `ingest.event_id_unusable`, `endpoint_id` `E` and `reason` `repeated`
- **AND** one record has `message` `ingest.accepted`
- **AND** no written line contains `evt_1` or `evt_2`

#### Scenario: Nothing is logged as accepted when storing fails
- **GIVEN** an active endpoint with token `T` and a failure while its event is stored
- **WHEN** a sender sends `POST /ingest/T`
- **THEN** the response is `500` problem+json
- **AND** no record with `message` `ingest.accepted` is written
