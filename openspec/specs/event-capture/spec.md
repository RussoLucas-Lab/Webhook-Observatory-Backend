# event-capture Specification

## Purpose
How webhooks are received on `POST /ingest/{token}`: what is accepted or rejected, what is stored, and how the token is kept secret.
## Requirements
### Requirement: Accept a webhook on an active endpoint
`POST /ingest/{token}` SHALL accept a request of any content type for the endpoint whose token is
`{token}` when that endpoint's status is `active` and, if the endpoint has a signature secret, the
request carries a valid signature (see the `signature-verification` capability). It MUST NOT require
or check the admin API key. Unless the request is a duplicate (see below), it SHALL store the
request as a new event of that endpoint and only after the event is durably stored respond `202`
with a JSON body with exactly the members `event_id` (UUID of the stored event), `status` (the
string `accepted`) and `received_at` (ISO 8601 timestamp with UTC offset, equal to the stored
event's `received_at`). Each request answered `202` MUST create exactly one new event. An endpoint
without a signature secret MUST NOT require any signature. When the endpoint has an
`event_id_header` and the request repeats the id of an event already stored for that endpoint, the
request is a duplicate: it creates no event and gets the `200` response defined by the
`event-deduplication` capability instead of `202`. An endpoint without an `event_id_header` MUST
store every such request as a new event, even when two requests are identical.

#### Scenario: JSON webhook accepted
- **GIVEN** an active endpoint `E` with token `T`
- **WHEN** a sender sends `POST /ingest/T` with `Content-Type: application/json` and body `{"type":"payment.succeeded"}`
- **THEN** the response status is `202` with keys exactly `event_id`, `status`, `received_at` and `status` `accepted`
- **AND** `GET /api/v1/events/{event_id}` returns that event with `endpoint_id` `E`, `method` `POST`, `content_type` `application/json` and `body_size` `28`

#### Scenario: Every request is a new event
- **GIVEN** an active endpoint with token `T` and no `event_id_header`
- **WHEN** a sender sends the same `POST /ingest/T` request twice
- **THEN** both responses are `202` with different `event_id` values

#### Scenario: Repeated event id is not a new event
- **GIVEN** an active endpoint with token `T` and `event_id_header` `X-Event-Id`
- **WHEN** a sender sends the same `POST /ingest/T` request twice, with header `X-Event-Id: evt_123`
- **THEN** the first response is `202` with `status` `accepted`
- **AND** the second response is `200` with `status` `duplicate` and the same `event_id`

#### Scenario: No admin key needed
- **GIVEN** an active endpoint with token `T`
- **WHEN** a sender sends `POST /ingest/T` without an `Authorization` header
- **THEN** the response status is `202`

#### Scenario: No signature needed without a secret
- **GIVEN** an active endpoint with token `T` and `has_signature_secret` `false`
- **WHEN** a sender sends `POST /ingest/T` without an `X-Signature` header
- **THEN** the response status is `202`

### Requirement: The body is stored byte-exact
The system SHALL store the request body exactly as received, without parsing, decoding or
re-serialising it, whatever its content type, together with its size in bytes and the value of the
`Content-Type` header (or no content type when the header is absent). An empty body MUST be accepted
and stored with size `0`.

#### Scenario: Non-JSON body
- **GIVEN** an active endpoint with token `T`
- **WHEN** a sender sends `POST /ingest/T` with `Content-Type: application/x-www-form-urlencoded` and body `a=1&b=%20x`
- **THEN** the response status is `202`
- **AND** `GET /api/v1/events/{event_id}/body` returns exactly the bytes `a=1&b=%20x`

#### Scenario: JSON body is not re-serialised
- **GIVEN** an active endpoint with token `T`
- **WHEN** a sender sends a JSON body with unusual spacing and key order, `{ "b":1,  "a" :2 }`
- **THEN** the stored body is byte-for-byte `{ "b":1,  "a" :2 }`

#### Scenario: Binary body
- **GIVEN** an active endpoint with token `T`
- **WHEN** a sender sends `POST /ingest/T` with `Content-Type: application/octet-stream` and the bytes `00 FF FE 80 0A`
- **THEN** the response status is `202` and the stored body is exactly those 5 bytes

#### Scenario: Empty body without content type
- **GIVEN** an active endpoint with token `T`
- **WHEN** a sender sends `POST /ingest/T` with no body and no `Content-Type` header
- **THEN** the response status is `202`
- **AND** the event has `body_size` `0` and `content_type` `null`

### Requirement: Unknown, disabled and revoked tokens are indistinguishable
The system SHALL reject with `404` problem+json a request to `POST /ingest/{token}` whose token
matches no endpoint, or matches an endpoint that is `disabled` or `revoked`. The status, headers relevant to
the client (`Content-Type`) and body bytes of these `404` responses MUST be identical for the same
path in all three cases, so a sender cannot tell whether a token ever existed. No event MUST be
stored. The admin API key MUST NOT be accepted in place of a token.

#### Scenario: Unknown token
- **WHEN** a sender sends `POST /ingest/not-a-real-token` with a body
- **THEN** the response status is `404` problem+json
- **AND** no event is stored

#### Scenario: Disabled endpoint
- **GIVEN** endpoint `E` with token `T` is `disabled`
- **WHEN** a sender sends `POST /ingest/T`
- **THEN** the response status is `404` problem+json and no event is stored
- **WHEN** `E` is re-enabled and the sender sends `POST /ingest/T` again
- **THEN** the response status is `202`

#### Scenario: Revoked endpoint
- **GIVEN** endpoint `E` with token `T` is `revoked`
- **WHEN** a sender sends `POST /ingest/T`
- **THEN** the response status is `404` problem+json and no event is stored

#### Scenario: Identical responses
- **GIVEN** token `T1` belongs to a disabled endpoint and token `T2` to a revoked endpoint, and `T3` matches no endpoint
- **WHEN** a sender sends `POST /ingest/T1`, `POST /ingest/T2` and `POST /ingest/T3` with the same body
- **THEN** all three responses have status `404`, the same `Content-Type` and byte-identical bodies

#### Scenario: Admin key is not a token
- **WHEN** a sender sends `POST /ingest/<ADMIN_API_KEY>`
- **THEN** the response status is `404` problem+json and no event is stored

### Requirement: Only POST is accepted
The ingest route SHALL accept only the `POST` method. Any other method on `/ingest/{token}` MUST be
rejected with `405` problem+json, whether or not the token is valid, and MUST NOT store an event.

#### Scenario: GET on an ingest URL
- **GIVEN** an active endpoint with token `T`
- **WHEN** a sender sends `GET /ingest/T` or `PUT /ingest/T`
- **THEN** the response status is `405` problem+json
- **AND** no event is stored

### Requirement: Request body size is limited
The system SHALL reject with `413` problem+json, storing nothing, any ingest request whose body is
larger than `MAX_INGEST_BODY_BYTES` bytes. When the request declares a `Content-Length` above the
limit it MUST be rejected before the body is read. When the length is not declared (chunked transfer
encoding) the limit MUST still be enforced by counting bytes as they arrive. A body of exactly
`MAX_INGEST_BODY_BYTES` bytes MUST be accepted. The size check applies only to requests for an
active endpoint; unknown, disabled and revoked tokens get the `404` defined above.

#### Scenario: Declared length over the limit
- **GIVEN** `MAX_INGEST_BODY_BYTES` is `1024` and an active endpoint with token `T`
- **WHEN** a sender sends `POST /ingest/T` with a 1025-byte body and a matching `Content-Length`
- **THEN** the response status is `413` problem+json
- **AND** no event is stored

#### Scenario: Chunked body over the limit
- **GIVEN** `MAX_INGEST_BODY_BYTES` is `1024` and an active endpoint with token `T`
- **WHEN** a sender sends `POST /ingest/T` with `Transfer-Encoding: chunked`, no `Content-Length`, and 2048 bytes in several chunks
- **THEN** the response status is `413` problem+json
- **AND** no event is stored

#### Scenario: Body of exactly the limit
- **GIVEN** `MAX_INGEST_BODY_BYTES` is `1024` and an active endpoint with token `T`
- **WHEN** a sender sends `POST /ingest/T` with a 1024-byte body
- **THEN** the response status is `202` and the event has `body_size` `1024`

#### Scenario: Oversized request to an unknown token
- **GIVEN** `MAX_INGEST_BODY_BYTES` is `1024`
- **WHEN** a sender sends `POST /ingest/not-a-real-token` with a 2048-byte body
- **THEN** the response status is `404` problem+json

### Requirement: Headers are stored filtered and redacted
The system SHALL store the request headers as an object mapping each lower-cased header name to its
value; when a header appears more than once its values MUST be joined with `, ` in the order
received. Hop-by-hop headers (`connection`, `keep-alive`, `proxy-connection`, `te`, `trailer`,
`transfer-encoding`, `upgrade`) MUST NOT be stored. The value of a sensitive header MUST be stored as
the string `[REDACTED]`, keeping its name so the operator can see that it was sent. A header is
sensitive when its name is `authorization`, `proxy-authorization`, `cookie`, `set-cookie` or
`x-api-key`, or when its name, lower-cased and with `_` read as `-`, contains `token`, `secret`,
`password`, `passwd`, `api-key`, `apikey` or `session`. When the endpoint has a signature secret,
the header named by the endpoint's `signature_header` (matched without regard to case) MUST be
stored truncated: the first 8 characters of its value followed by `…` (U+2026), so the operator can
see that a signature was sent without the stored event containing it; if that header is also
sensitive by the rules above, `[REDACTED]` takes precedence. When the endpoint has no signature
secret, that header is treated like any other. Every other header MUST be stored with its value
unchanged. No stored header value MUST ever contain the original value of a sensitive header or the
full value of a verified signature.

#### Scenario: Sensitive headers redacted
- **GIVEN** an active endpoint with token `T`
- **WHEN** a sender sends `POST /ingest/T` with headers `Authorization: Bearer abc123`, `Cookie: sid=xyz`, `X-Api-Key: k-1`, `X-Webhook-Token: t-2`, `X-Client-Secret: s-3` and `X-Session-Id: s-4`
- **THEN** the event's `headers` contain `authorization`, `cookie`, `x-api-key`, `x-webhook-token`, `x-client-secret` and `x-session-id`, each with value `[REDACTED]`
- **AND** none of `abc123`, `sid=xyz`, `k-1`, `t-2`, `s-3`, `s-4` appears anywhere in the event detail response

#### Scenario: Ordinary headers kept
- **GIVEN** an active endpoint with token `T`
- **WHEN** a sender sends `POST /ingest/T` with headers `User-Agent: Stripe/1.0` and `X-Request-Id: req_42`
- **THEN** the event's `headers` contain `user-agent` `Stripe/1.0` and `x-request-id` `req_42`

#### Scenario: Hop-by-hop headers dropped
- **GIVEN** an active endpoint with token `T`
- **WHEN** a sender sends a chunked `POST /ingest/T` with `Connection: keep-alive`
- **THEN** the event's `headers` contain neither `connection` nor `transfer-encoding`

#### Scenario: Repeated header
- **GIVEN** an active endpoint with token `T`
- **WHEN** a sender sends `POST /ingest/T` with `X-Tag: a` and `X-Tag: b`
- **THEN** the event's `headers` contain `x-tag` with value `a, b`

#### Scenario: Signature header stored truncated
- **GIVEN** an active endpoint with token `T`, signature secret `whsec-test-123` and `signature_header` `X-Signature`
- **WHEN** a sender sends `POST /ingest/T` with body `{"type":"payment.succeeded"}` and `X-Signature: 485030f49362e3fd1564e7e710c659ae1d44dd077887f4c249ad66a7234304fb`, and gets `202`
- **THEN** the event's `headers` contain `x-signature` with value `485030f4…`
- **AND** the string `485030f49362e3fd` does not appear anywhere in the event detail response

#### Scenario: Prefixed signature stored truncated
- **GIVEN** an active endpoint with token `T`, signature secret `S` and `signature_header` `X-Hub-Signature-256`
- **WHEN** a sender sends a `POST /ingest/T` whose `X-Hub-Signature-256` is `sha256=` followed by the valid signature, and gets `202`
- **THEN** the event's `headers` contain `x-hub-signature-256` with a value of 9 characters that starts with `sha256=` and ends with `…`

#### Scenario: Sensitive signature header is fully redacted
- **GIVEN** an active endpoint with token `T`, a signature secret and `signature_header` `X-Webhook-Secret-Signature`
- **WHEN** a sender sends a validly signed `POST /ingest/T` and gets `202`
- **THEN** the event's `headers` contain `x-webhook-secret-signature` with value `[REDACTED]`

#### Scenario: Signature header kept when the endpoint has no secret
- **GIVEN** an active endpoint with token `T` and no signature secret
- **WHEN** a sender sends `POST /ingest/T` with `X-Signature: 485030f49362e3fd1564e7e710c659ae1d44dd077887f4c249ad66a7234304fb`
- **THEN** the event's `headers` contain `x-signature` with that full value

### Requirement: Query parameters are stored filtered and redacted
The system SHALL store the query parameters of the ingest request as an object mapping each
parameter name (as sent) to the list of its values in the order received. A parameter is sensitive
under the same name rules as headers (compared lower-cased, with `_` read as `-`); each value of a
sensitive parameter MUST be stored as `[REDACTED]`. A request without a query string stores an empty
object. A NUL character in a decoded parameter name or value MUST be stored as U+FFFD (`�`) instead
of failing the request.

#### Scenario: Query parameters stored
- **GIVEN** an active endpoint with token `T`
- **WHEN** a sender sends `POST /ingest/T?source=stripe&tag=a&tag=b`
- **THEN** the event's `query_params` is `{"source": ["stripe"], "tag": ["a", "b"]}`

#### Scenario: Sensitive query parameters redacted
- **GIVEN** an active endpoint with token `T`
- **WHEN** a sender sends `POST /ingest/T?access_token=abc&API_KEY=def&page=2`
- **THEN** the event's `query_params` is `{"access_token": ["[REDACTED]"], "API_KEY": ["[REDACTED]"], "page": ["2"]}`

#### Scenario: NUL in a query value
- **GIVEN** an active endpoint with token `T`
- **WHEN** a sender sends `POST /ingest/T?x=a%00b`
- **THEN** the response status is `202` and the event's `query_params` is `{"x": ["a�b"]}`

#### Scenario: No query string
- **GIVEN** an active endpoint with token `T`
- **WHEN** a sender sends `POST /ingest/T` without a query string
- **THEN** the event's `query_params` is `{}`

### Requirement: Source IP is recorded
The system SHALL record as the event's `source_ip` the IP address of the client connected to the
API, or no address when it is unknown. Client-supplied forwarding headers such as `X-Forwarded-For`
MUST NOT be used to determine `source_ip` (they are stored as ordinary headers).

#### Scenario: Peer address recorded
- **GIVEN** an active endpoint with token `T`
- **WHEN** a sender connected from `203.0.113.7` sends `POST /ingest/T`
- **THEN** the event's `source_ip` is `203.0.113.7`

#### Scenario: Forwarded header not trusted
- **GIVEN** an active endpoint with token `T`
- **WHEN** a sender connected from `203.0.113.7` sends `POST /ingest/T` with `X-Forwarded-For: 198.51.100.1`
- **THEN** the event's `source_ip` is `203.0.113.7`
- **AND** the event's `headers` contain `x-forwarded-for` `198.51.100.1`

### Requirement: Revocation and disabling win over in-flight requests
An ingest request SHALL store its event only if the endpoint is still `active` at the moment the
event is stored. If the endpoint is disabled or revoked after the request's token was looked up but
before its event is stored, the request MUST be rejected with the same `404` problem+json and store
nothing. Once a revoke request has returned, no ingest request for that endpoint MUST ever be
accepted.

#### Scenario: Revoked while the body is being received
- **GIVEN** an active endpoint `E` with token `T`
- **AND** a sender has started `POST /ingest/T` and the token has been looked up, but the body is not complete
- **WHEN** `E` is revoked and then the sender completes the body
- **THEN** the ingest response status is `404` problem+json
- **AND** no event is stored for `E`

#### Scenario: Concurrent ingest and revoke
- **GIVEN** an active endpoint `E` with token `T`
- **WHEN** an ingest request and a revoke for `E` run concurrently
- **THEN** either the ingest response is `202` and its event exists, or it is `404` and no event was stored
- **AND** an ingest request sent after the revoke returned gets `404`

### Requirement: The ingest token is not exposed in responses or logs
The system SHALL NOT include the token in any response of the ingest route, including every error
response (`401`, `404`, `405`, `413`, `422`, `500`): the problem+json `instance` member MUST be `/ingest/[REDACTED]` instead
of the real path. This also applies to malformed forms of the ingest URL: repeated leading slashes
(`//ingest/{token}`) and anything after the token, including a trailing slash. Those MUST be
rejected with `404` problem+json, never redirected, and MUST NOT store an event. No log record emitted by the API process, including the HTTP access log, MUST
contain the token or the query string of an ingest request; the access log MUST show the ingest path
as `/ingest/[REDACTED]`.

#### Scenario: Error response does not echo the token
- **GIVEN** an endpoint with token `T` that is `disabled`
- **WHEN** a sender sends `POST /ingest/T`
- **THEN** the response body does not contain `T`
- **AND** its `instance` is `/ingest/[REDACTED]`

#### Scenario: Oversize error does not echo the token
- **GIVEN** `MAX_INGEST_BODY_BYTES` is `1024` and an active endpoint with token `T`
- **WHEN** a sender sends `POST /ingest/T` with a 2048-byte body
- **THEN** the `413` response body does not contain `T`

#### Scenario: Signature error does not echo the token
- **GIVEN** an active endpoint with token `T` and a signature secret
- **WHEN** a sender sends `POST /ingest/T` without a signature
- **THEN** the `401` response body and headers do not contain `T`
- **AND** its `instance` is `/ingest/[REDACTED]`

#### Scenario: Token and query not logged
- **GIVEN** log capture at `DEBUG` level, including the HTTP access log
- **AND** an active endpoint with token `T`
- **WHEN** a sender sends `POST /ingest/T?api_key=q-secret` and `POST /ingest/unknown-token-xyz`
- **THEN** no captured log record contains `T`, `q-secret` or `unknown-token-xyz`
- **AND** the access log records show the path `/ingest/[REDACTED]`

#### Scenario: Trailing slash is not redirected
- **GIVEN** an active endpoint with token `T`
- **WHEN** a sender sends `POST /ingest/T/`
- **THEN** the response status is `404` problem+json and no event is stored
- **AND** neither the response headers nor the body contain `T`

#### Scenario: Repeated leading slash
- **GIVEN** an active endpoint with token `T`
- **WHEN** a sender sends `POST //ingest/T`
- **THEN** the response status is `404` problem+json, the body does not contain `T`
- **AND** the access log shows the path as `/ingest/[REDACTED]`

#### Scenario: Accepted response does not echo the token
- **GIVEN** an active endpoint with token `T`
- **WHEN** a sender sends `POST /ingest/T`
- **THEN** the `202` response body and headers do not contain `T`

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

