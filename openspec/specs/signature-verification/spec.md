# signature-verification Specification

## Purpose
Verify that an ingest request was signed with the secret of its endpoint, so that an endpoint with a secret stores and forwards only authentic webhooks.
## Requirements
### Requirement: Signed endpoints accept only requests with a valid signature
When an ingest endpoint has a signature secret, `POST /ingest/{token}` SHALL accept a request only if
it carries a valid signature. The signature of a request is the HMAC-SHA256 of the request body,
keyed with the UTF-8 bytes of the endpoint's signature secret, written as 64 hexadecimal digits;
below, `sig(S, B)` means that value in lower case for secret `S` and body `B`. The signature MUST be
read from the request header named by the endpoint's `signature_header`, matched without regard to
case. The header value MAY start with the prefix `sha256=`, which is removed before comparing, and
its hexadecimal digits MUST be accepted in upper or lower case. A request with a valid signature is
accepted exactly like a request to an endpoint without a secret: `202`, one new event, and one
delivery per active linked destination.

#### Scenario: Valid signature accepted
- **GIVEN** an active endpoint with token `T`, signature secret `whsec-test-123` and `signature_header` `X-Signature`
- **WHEN** a sender sends `POST /ingest/T` with body `{"type":"payment.succeeded"}` and header `X-Signature: 485030f49362e3fd1564e7e710c659ae1d44dd077887f4c249ad66a7234304fb`
- **THEN** the response status is `202` with keys exactly `event_id`, `status`, `received_at`
- **AND** `GET /api/v1/events/{event_id}/body` returns exactly `{"type":"payment.succeeded"}`

#### Scenario: Prefix sha256= accepted
- **GIVEN** an active endpoint with token `T` and signature secret `S`
- **WHEN** a sender sends `POST /ingest/T` with body `B` and header `X-Signature: sha256=` followed by `sig(S, B)`
- **THEN** the response status is `202`

#### Scenario: Upper-case hexadecimal accepted
- **GIVEN** an active endpoint with token `T` and signature secret `S`
- **WHEN** a sender sends `POST /ingest/T` with body `B` and `X-Signature` equal to `sig(S, B)` in upper case
- **THEN** the response status is `202`

#### Scenario: Header name is case-insensitive
- **GIVEN** an active endpoint with token `T`, signature secret `S` and `signature_header` `X-Hub-Signature-256`
- **WHEN** a sender sends `POST /ingest/T` with body `B` and header `x-hub-signature-256: sha256=` followed by `sig(S, B)`
- **THEN** the response status is `202`

#### Scenario: Empty body
- **GIVEN** an active endpoint with token `T` and signature secret `whsec-test-123`
- **WHEN** a sender sends `POST /ingest/T` with no body and header `X-Signature: 8c231f17186bbe653b221d9af1ee9c919b95942819da298d5012b0d986bd281b`
- **THEN** the response status is `202` and the event has `body_size` `0`

#### Scenario: Signed event is queued for delivery
- **GIVEN** an active endpoint with token `T` and signature secret `S`, linked to an active destination `D`
- **WHEN** a sender sends a validly signed `POST /ingest/T` and gets `202` with `event_id` `V`
- **THEN** `GET /api/v1/deliveries?event_id=V` returns exactly one `pending` delivery to `D`

### Requirement: The signature is verified over the raw body bytes
The system SHALL compute the expected signature over the request body bytes exactly as received,
before any parsing or decoding and whatever the content type. A signature computed over a different
byte sequence that represents the same data (re-serialised JSON, different whitespace, key order,
escaping or character encoding) MUST NOT be accepted. Nothing but the body (not the URL, query
string, method or headers) is part of the signed content.

#### Scenario: JSON with unusual spacing
- **GIVEN** an active endpoint with token `T` and signature secret `S`
- **WHEN** a sender sends `POST /ingest/T` with `Content-Type: application/json`, body `{ "b":1,  "a" :2 }` and `X-Signature` equal to `sig(S, { "b":1,  "a" :2 })`
- **THEN** the response status is `202` and the stored body is byte-for-byte `{ "b":1,  "a" :2 }`

#### Scenario: Signature of the re-serialised JSON is rejected
- **GIVEN** an active endpoint with token `T` and signature secret `S`
- **WHEN** a sender sends `POST /ingest/T` with body `{ "b":1,  "a" :2 }` and `X-Signature` equal to `sig(S, {"a":2,"b":1})` or to `sig(S, {"b":1,"a":2})`
- **THEN** each response status is `401`

#### Scenario: Binary body
- **GIVEN** an active endpoint with token `T` and signature secret `S`
- **WHEN** a sender sends `POST /ingest/T` with `Content-Type: application/octet-stream`, the bytes `00 FF FE 80 0A` and `X-Signature` equal to the signature of those 5 bytes
- **THEN** the response status is `202`

#### Scenario: Query string and content type are not signed
- **GIVEN** an active endpoint with token `T` and signature secret `S`
- **WHEN** a sender sends `POST /ingest/T?source=stripe` with `Content-Type: text/plain`, body `B` and `X-Signature` equal to `sig(S, B)`
- **THEN** the response status is `202`

### Requirement: Requests without a valid signature are rejected with 401
The system SHALL respond `401` problem+json to an ingest request that does not carry a valid
signature when its endpoint has a signature secret; it MUST NOT store an event and MUST NOT create
any delivery.
This applies when the signature header is absent, when its value is empty or is not 64 hexadecimal
digits (after removing an optional `sha256=` prefix), when the header appears more than once, and
when the value does not equal the expected signature for the body received. The status, the
`Content-Type` and the body bytes of the `401` response MUST be identical in all these cases, and
the response MUST NOT carry a `WWW-Authenticate` header. A signature sent in any header other than
the endpoint's `signature_header` MUST be ignored. The admin API key MUST NOT be accepted in place
of a signature.

#### Scenario: Missing signature header
- **GIVEN** an active endpoint with token `T` and a signature secret
- **WHEN** a sender sends `POST /ingest/T` with a body and no `X-Signature` header
- **THEN** the response status is `401` problem+json with `title` `Unauthorized` and `status` `401`
- **AND** no event is stored

#### Scenario: Signature made with another secret
- **GIVEN** an active endpoint with token `T` and signature secret `whsec-test-123`
- **WHEN** a sender sends `POST /ingest/T` with body `B` and `X-Signature` equal to `sig(whsec-other-999, B)`
- **THEN** the response status is `401` problem+json and no event is stored

#### Scenario: Body changed after signing
- **GIVEN** an active endpoint with token `T` and signature secret `S`
- **WHEN** a sender sends `POST /ingest/T` with body `{"amount":9000}` and `X-Signature` equal to `sig(S, {"amount":10})`
- **THEN** the response status is `401` problem+json and no event is stored

#### Scenario: Malformed signature values
- **GIVEN** an active endpoint with token `T` and signature secret `S`
- **WHEN** a sender sends `POST /ingest/T` with body `B` and `X-Signature` equal to an empty value, `sha256=`, `not-hex`, the first 63 digits of `sig(S, B)`, `sig(S, B)` followed by `00`, `sha1=` followed by `sig(S, B)`, or a value containing a non-ASCII character
- **THEN** each response status is `401` problem+json and no event is stored

#### Scenario: Repeated signature header
- **GIVEN** an active endpoint with token `T` and signature secret `S`
- **WHEN** a sender sends `POST /ingest/T` with body `B` and two `X-Signature` headers, one equal to `sig(S, B)` and one with another value
- **THEN** the response status is `401` problem+json and no event is stored

#### Scenario: Signature in another header is ignored
- **GIVEN** an active endpoint with token `T`, signature secret `S` and `signature_header` `X-Hub-Signature-256`
- **WHEN** a sender sends `POST /ingest/T` with body `B` and header `X-Signature` equal to `sig(S, B)` but no `X-Hub-Signature-256` header
- **THEN** the response status is `401` problem+json

#### Scenario: No event and no delivery
- **GIVEN** an active endpoint with token `T` and a signature secret, linked to an active destination
- **WHEN** a sender sends `POST /ingest/T` with a wrong signature
- **THEN** the response status is `401`
- **AND** `GET /api/v1/events?endpoint_id=…` returns no items and no delivery exists

#### Scenario: Identical rejections
- **GIVEN** an active endpoint with token `T` and signature secret `S`
- **WHEN** a sender sends `POST /ingest/T` with the same body four times: without a signature header, with `X-Signature: not-hex`, with a well-formed but wrong signature, and with two `X-Signature` headers
- **THEN** all four responses have status `401`, the same `Content-Type`, byte-identical bodies and no `WWW-Authenticate` header

#### Scenario: Admin key is not a signature
- **GIVEN** an active endpoint with token `T` and a signature secret
- **WHEN** a sender sends `POST /ingest/T` with `Authorization: Bearer <ADMIN_API_KEY>` and no valid signature
- **THEN** the response status is `401` and no event is stored

### Requirement: Endpoints without a signature secret are not verified
When an ingest endpoint has no signature secret, the system SHALL NOT verify or require any
signature: requests are accepted, rejected and stored exactly as defined by the `event-capture`
capability, whether or not they carry a header named like the endpoint's `signature_header`.

#### Scenario: Unsigned request accepted
- **GIVEN** an active endpoint with token `T` and no signature secret
- **WHEN** a sender sends `POST /ingest/T` with a body and no `X-Signature` header
- **THEN** the response status is `202`

#### Scenario: Signature header on an unverified endpoint
- **GIVEN** an active endpoint with token `T` and no signature secret
- **WHEN** a sender sends `POST /ingest/T` with a body and header `X-Signature: not-a-real-signature`
- **THEN** the response status is `202`
- **AND** the event's `headers` contain `x-signature` with value `not-a-real-signature`

### Requirement: Token and size checks come before the signature check
The system SHALL apply the checks of an ingest request in a fixed order. First the token: a request
whose token is unknown, or belongs to a `disabled` or `revoked` endpoint, MUST get the `404` defined
by the `event-capture` capability, byte-identical whether or not the endpoint has a signature secret
and whatever signature the request carries. Then the size limit: a request to an active endpoint
whose body exceeds `MAX_INGEST_BODY_BYTES` MUST get `413`, whether its signature is valid, invalid
or absent. Only then the signature: `401` is returned only for a request to an active endpoint whose
body is within the limit. A method other than `POST` MUST get `405` regardless of signature.

#### Scenario: Unknown token with a signature header
- **WHEN** a sender sends `POST /ingest/not-a-real-token` with a body and an `X-Signature` header
- **THEN** the response status is `404` problem+json, byte-identical to the response without that header

#### Scenario: Disabled and revoked signed endpoints stay indistinguishable
- **GIVEN** token `T1` belongs to a disabled endpoint with signature secret `S`, token `T2` to a revoked endpoint with signature secret `S`, and `T3` matches no endpoint
- **WHEN** a sender sends `POST /ingest/T1`, `POST /ingest/T2` and `POST /ingest/T3` with the same body `B`, once with `X-Signature` equal to `sig(S, B)`, once with a wrong signature and once without the header
- **THEN** all nine responses have status `404`, the same `Content-Type` and byte-identical bodies
- **AND** no event is stored

#### Scenario: Oversized unsigned request
- **GIVEN** `MAX_INGEST_BODY_BYTES` is `1024` and an active endpoint with token `T` and a signature secret
- **WHEN** a sender sends `POST /ingest/T` with a 2048-byte body and no signature header
- **THEN** the response status is `413` problem+json

#### Scenario: Oversized request with a valid signature
- **GIVEN** `MAX_INGEST_BODY_BYTES` is `1024` and an active endpoint with token `T` and signature secret `S`
- **WHEN** a sender sends `POST /ingest/T` with a 2048-byte body `B` and `X-Signature` equal to `sig(S, B)`
- **THEN** the response status is `413` problem+json and no event is stored

#### Scenario: Body of exactly the limit is verified
- **GIVEN** `MAX_INGEST_BODY_BYTES` is `1024` and an active endpoint with token `T` and signature secret `S`
- **WHEN** a sender sends `POST /ingest/T` with a 1024-byte body `B`, once with `X-Signature` equal to `sig(S, B)` and once with a wrong signature
- **THEN** the first response status is `202` and the second is `401`

#### Scenario: Other method on a signed endpoint
- **GIVEN** an active endpoint with token `T` and a signature secret
- **WHEN** a sender sends `GET /ingest/T` without a signature header
- **THEN** the response status is `405` problem+json

### Requirement: Signature settings changes apply to every later request
An ingest request SHALL be verified against the signature settings (secret and header name) the
endpoint has at the moment its event is stored. Once a request that sets, replaces or removes the
signature secret, or changes `signature_header`, has returned, every ingest request stored afterwards
MUST be judged by the new settings only: a replaced secret is no longer accepted. This includes
requests whose token had already been looked up, or whose body was still being received, when the
settings changed. Events stored before a change MUST NOT be modified, removed or re-verified, and
replaying a stored event MUST NOT depend on the endpoint's signature settings.

#### Scenario: Setting a secret turns verification on
- **GIVEN** an active endpoint `E` with token `T` and no signature secret, which has accepted an unsigned event `V1`
- **WHEN** a client sets `signature_secret` `S` on `E` and a sender then sends an unsigned `POST /ingest/T`
- **THEN** the response status is `401`
- **AND** a request signed with `S` gets `202`
- **AND** event `V1` is still returned unchanged by `GET /api/v1/events/V1`

#### Scenario: Replaced secret is rejected at once
- **GIVEN** an active endpoint `E` with token `T` and signature secret `S1`
- **WHEN** a client replaces the secret with `S2`
- **THEN** a request with body `B` and `X-Signature` equal to `sig(S1, B)` gets `401`
- **AND** the same body with `X-Signature` equal to `sig(S2, B)` gets `202`

#### Scenario: Removing the secret turns verification off
- **GIVEN** an active endpoint `E` with token `T` and a signature secret
- **WHEN** a client sends `PATCH /api/v1/endpoints/E` with `{"signature_secret": null}` and a sender then sends an unsigned `POST /ingest/T`
- **THEN** the response status is `202`

#### Scenario: Changing the header name
- **GIVEN** an active endpoint `E` with token `T`, signature secret `S` and `signature_header` `X-Signature`
- **WHEN** a client changes `signature_header` to `X-Hub-Signature-256`
- **THEN** a request with body `B` and only `X-Signature` equal to `sig(S, B)` gets `401`
- **AND** a request with body `B` and `X-Hub-Signature-256` equal to `sig(S, B)` gets `202`

#### Scenario: Secret set while the body is being received
- **GIVEN** an active endpoint `E` with token `T` and no signature secret
- **AND** a sender has started an unsigned `POST /ingest/T` and the token has been looked up, but the body is not complete
- **WHEN** a client sets a signature secret on `E` and then the sender completes the body
- **THEN** the ingest response status is `401` and no event is stored for `E`

#### Scenario: Stored events can be replayed after a secret is set
- **GIVEN** an event `V` accepted on endpoint `E` while `E` had no signature secret, and an active destination `D` of the same project
- **WHEN** a client sets a signature secret on `E` and then sends `POST /api/v1/events/V/replay` with `{"destination_id": "D"}`
- **THEN** the response status is `201`

### Requirement: An unreadable signature secret fails closed
The system SHALL NOT accept any ingest request for an endpoint whose stored signature secret cannot
be decrypted with the current `SECRETS_ENCRYPTION_KEY`: it MUST respond `500` problem+json and store nothing, even when the request carries a signature that would
be valid for the original secret. Replacing or removing the secret through the admin API MUST still
be possible and MUST restore normal behaviour.

#### Scenario: Secret encrypted with another key
- **GIVEN** an active endpoint `E` with token `T` whose stored signature secret was encrypted with a different `SECRETS_ENCRYPTION_KEY`
- **WHEN** a sender sends `POST /ingest/T` with a body and any `X-Signature` value
- **THEN** the response status is `500` problem+json with `instance` `/ingest/[REDACTED]`
- **AND** no event is stored

#### Scenario: Re-entering the secret repairs the endpoint
- **GIVEN** the endpoint `E` of the previous scenario
- **WHEN** a client sends `PATCH /api/v1/endpoints/E` with `{"signature_secret": "S"}` and a sender then sends a request signed with `S`
- **THEN** the `PATCH` response status is `200` and the ingest response status is `202`

### Requirement: Secrets and signature values are never exposed by ingest
No response of the ingest route and no log record emitted by the API process MUST contain the
endpoint's signature secret, the signature value a request carried, or the signature value the
system expected. A `401` response MUST NOT reveal which part of the verification failed, and its
`instance` member MUST be `/ingest/[REDACTED]`. A rejected request MAY be logged with the endpoint
id and a reason code only.

#### Scenario: Rejection does not echo signatures or secrets
- **GIVEN** an active endpoint with token `T` and signature secret `whsec-s3cr3t-value`
- **WHEN** a sender sends `POST /ingest/T` with body `B` and `X-Signature: deadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeef`
- **THEN** the `401` response body contains none of `whsec-s3cr3t-value`, `deadbeef`, `sig(whsec-s3cr3t-value, B)` or `T`
- **AND** its `instance` is `/ingest/[REDACTED]`

#### Scenario: Nothing sensitive is logged
- **GIVEN** log capture at `DEBUG` level, including the HTTP access log
- **AND** an active endpoint with token `T` and signature secret `whsec-s3cr3t-value`
- **WHEN** a sender sends one validly signed request and one with `X-Signature: deadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeef`
- **THEN** no captured log record contains `whsec-s3cr3t-value`, `deadbeef`, the valid signature value or `T`

#### Scenario: Rejection is logged without values
- **GIVEN** log capture at `INFO` level and an active endpoint `E` with a signature secret
- **WHEN** a sender sends a request with a wrong signature
- **THEN** one captured log record names the endpoint id `E` and a reason code, and contains no header value

