## MODIFIED Requirements

### Requirement: Accept a webhook on an active endpoint
`POST /ingest/{token}` SHALL accept a request of any content type for the endpoint whose token is
`{token}` when that endpoint's status is `active` and, if the endpoint has a signature secret, the
request carries a valid signature (see the `signature-verification` capability). It MUST NOT require
or check the admin API key. It SHALL store the request as a new event of that endpoint and only
after the event is durably stored respond `202` with a JSON body with exactly the members `event_id`
(UUID of the stored event), `status` (the string `accepted`) and `received_at` (ISO 8601 timestamp
with UTC offset, equal to the stored event's `received_at`). Each accepted request MUST create
exactly one new event. An endpoint without a signature secret MUST NOT require any signature.

#### Scenario: JSON webhook accepted
- **GIVEN** an active endpoint `E` with token `T`
- **WHEN** a sender sends `POST /ingest/T` with `Content-Type: application/json` and body `{"type":"payment.succeeded"}`
- **THEN** the response status is `202` with keys exactly `event_id`, `status`, `received_at` and `status` `accepted`
- **AND** `GET /api/v1/events/{event_id}` returns that event with `endpoint_id` `E`, `method` `POST`, `content_type` `application/json` and `body_size` `28`

#### Scenario: Every request is a new event
- **GIVEN** an active endpoint with token `T`
- **WHEN** a sender sends the same `POST /ingest/T` request twice
- **THEN** both responses are `202` with different `event_id` values

#### Scenario: No admin key needed
- **GIVEN** an active endpoint with token `T`
- **WHEN** a sender sends `POST /ingest/T` without an `Authorization` header
- **THEN** the response status is `202`

#### Scenario: No signature needed without a secret
- **GIVEN** an active endpoint with token `T` and `has_signature_secret` `false`
- **WHEN** a sender sends `POST /ingest/T` without an `X-Signature` header
- **THEN** the response status is `202`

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
