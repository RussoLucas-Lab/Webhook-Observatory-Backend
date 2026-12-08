## MODIFIED Requirements

### Requirement: Endpoint representation
An ingest endpoint SHALL be represented in admin responses as a JSON object with exactly the members
`id` (UUID), `project_id` (UUID), `name` (string), `token_prefix` (string of 8 characters equal to
the first 8 characters of the endpoint's token), `status` (one of `active`, `disabled`, `revoked`),
`signature_header` (string: the name of the request header that carries the signature),
`has_signature_secret` (boolean: `true` when a signature secret is stored for the endpoint),
`event_id_header` (string: the name of the request header that carries the provider's event id, or
`null` when the endpoint does not deduplicate), `created_at`, `updated_at` (ISO 8601 timestamps with
UTC offset) and `revoked_at` (ISO 8601 timestamp with UTC offset, or `null`). `revoked_at` MUST be
`null` unless `status` is `revoked`, and MUST be set when it is. The only exception is the create
response, defined below. All examples below assume a valid admin key is sent.

#### Scenario: Response shape
- **GIVEN** an endpoint exists that was created with only a `name`
- **WHEN** a client sends `GET /api/v1/endpoints/{id}`
- **THEN** the body has exactly the keys `id`, `project_id`, `name`, `token_prefix`, `status`, `signature_header`, `has_signature_secret`, `event_id_header`, `created_at`, `updated_at`, `revoked_at`
- **AND** `created_at` and `updated_at` parse as timezone-aware ISO 8601 timestamps in UTC
- **AND** `revoked_at` is `null` and `status` is `active`
- **AND** `signature_header` is `X-Signature`, `has_signature_secret` is `false` and `event_id_header` is `null`

#### Scenario: Endpoint with a signature secret
- **GIVEN** an endpoint was created with `signature_secret` `whsec-test-123` and `signature_header` `X-Hub-Signature-256`
- **WHEN** a client sends `GET /api/v1/endpoints/{id}`
- **THEN** `has_signature_secret` is `true` and `signature_header` is `X-Hub-Signature-256`
- **AND** the body has exactly the same keys as an endpoint without a secret

#### Scenario: Endpoint with an event id header
- **GIVEN** an endpoint was created with `event_id_header` `X-GitHub-Delivery`
- **WHEN** a client sends `GET /api/v1/endpoints/{id}` and `GET /api/v1/projects/{project_id}/endpoints`
- **THEN** both show `event_id_header` `X-GitHub-Delivery` for that endpoint
- **AND** the body has exactly the same keys as an endpoint without an event id header

### Requirement: Create an endpoint with a one-time token
`POST /api/v1/projects/{project_id}/endpoints` SHALL accept a JSON body with a required `name`
(string, 1 to 120 characters; not unique) and the optional members `signature_secret` and
`signature_header` (rules in "Signature settings are validated") and `event_id_header` (rules in
"The event id header is validated"), and nothing else; any other member (including `status` or
`token`) MUST be rejected with `422`. When `signature_secret` is absent or `null` the endpoint is
created without a signature secret; when `signature_header` is absent it is `X-Signature`; when
`event_id_header` is absent or `null` the endpoint is created without one (no deduplication). On
success it SHALL generate a new random token, store the endpoint with `status` `active`, and respond
`201` with the endpoint representation plus two extra members: `token` (the full token) and
`ingest_url` (the value of `PUBLIC_BASE_URL` without a trailing slash, followed by `/ingest/` and
the token). The token MUST be at least 43 characters drawn from the URL-safe alphabet
`A–Z a–z 0–9 - _`, so it can appear in a URL path without encoding. The `201` response MUST carry
`Cache-Control: no-store`. `created_at` MUST equal `updated_at` on creation.

#### Scenario: Create returns token and ingest URL once
- **GIVEN** a project `P` exists and `PUBLIC_BASE_URL` is `http://localhost:8000`
- **WHEN** a client sends `POST /api/v1/projects/P/endpoints` with `{"name": "Stripe"}`
- **THEN** the response status is `201` with `Cache-Control: no-store`
- **AND** the body contains `project_id` `P`, `name` `Stripe`, `status` `active`, `revoked_at` `null` and `created_at` equal to `updated_at`
- **AND** `token` is at least 43 characters of `[A-Za-z0-9_-]`
- **AND** `ingest_url` equals `http://localhost:8000/ingest/` followed by `token`
- **AND** `token_prefix` equals the first 8 characters of `token`
- **AND** `signature_header` is `X-Signature`, `has_signature_secret` is `false` and `event_id_header` is `null`

#### Scenario: Create with signature settings
- **GIVEN** a project `P` exists
- **WHEN** a client sends `POST /api/v1/projects/P/endpoints` with `{"name": "GitHub", "signature_secret": "whsec-test-123", "signature_header": "X-Hub-Signature-256"}`
- **THEN** the response status is `201` with `has_signature_secret` `true` and `signature_header` `X-Hub-Signature-256`
- **AND** the body contains `token` and `ingest_url` and no member named `signature_secret`

#### Scenario: Create with a secret and the default header
- **WHEN** a client sends `POST /api/v1/projects/P/endpoints` with `{"name": "Billing", "signature_secret": "whsec-test-123"}`
- **THEN** the response status is `201` with `has_signature_secret` `true` and `signature_header` `X-Signature`

#### Scenario: Create with a null secret
- **WHEN** a client sends `POST /api/v1/projects/P/endpoints` with `{"name": "Billing", "signature_secret": null}`
- **THEN** the response status is `201` with `has_signature_secret` `false`

#### Scenario: Create with an event id header
- **GIVEN** a project `P` exists
- **WHEN** a client sends `POST /api/v1/projects/P/endpoints` with `{"name": "GitHub", "event_id_header": "X-GitHub-Delivery"}`
- **THEN** the response status is `201` with `event_id_header` `X-GitHub-Delivery`
- **AND** the body contains `token` and `ingest_url`

#### Scenario: Create with a null event id header
- **WHEN** a client sends `POST /api/v1/projects/P/endpoints` with `{"name": "Billing", "event_id_header": null}`
- **THEN** the response status is `201` with `event_id_header` `null`

#### Scenario: Base URL with trailing slash
- **GIVEN** `PUBLIC_BASE_URL` is `https://hooks.example.com/`
- **WHEN** a client creates an endpoint
- **THEN** `ingest_url` starts with `https://hooks.example.com/ingest/` (no double slash)

#### Scenario: Tokens are unique per endpoint
- **GIVEN** a project `P` exists
- **WHEN** a client creates two endpoints in `P` with the same name
- **THEN** both responses are `201` with different `id` and different `token`

#### Scenario: Unknown project
- **WHEN** a client sends `POST /api/v1/projects/6f1c3a7e-0000-4000-8000-000000000000/endpoints` with `{"name": "Stripe"}` and no such project exists
- **THEN** the response status is `404` problem+json
- **AND** no endpoint is stored

#### Scenario: Malformed project id
- **WHEN** a client sends `POST /api/v1/projects/not-a-uuid/endpoints` with `{"name": "Stripe"}`
- **THEN** the response status is `422` problem+json with an `errors` item whose `loc` ends with `"project_id"`

#### Scenario: Invalid name
- **WHEN** a client sends `POST /api/v1/projects/P/endpoints` with `{}`, `{"name": ""}`, `{"name": null}` or a `name` of 121 characters
- **THEN** each response status is `422` problem+json with an `errors` item whose `loc` ends with `"name"`

#### Scenario: Name of maximum length
- **WHEN** a client sends `POST /api/v1/projects/P/endpoints` with a `name` of exactly 120 characters
- **THEN** the response status is `201`

#### Scenario: Client cannot choose token or status
- **WHEN** a client sends `POST /api/v1/projects/P/endpoints` with `{"name": "Stripe", "token": "my-own-token"}`, `{"name": "Stripe", "status": "disabled"}` or `{"name": "Stripe", "has_signature_secret": true}`
- **THEN** the response status is `422` and no endpoint is stored

### Requirement: Partially update an endpoint
`PATCH /api/v1/endpoints/{endpoint_id}` SHALL accept a JSON body with optional members `name` (same
rules as on create, not `null`), `status` (only `active` or `disabled`, not `null`),
`signature_header` (same rules as on create, not `null`), `signature_secret` and `event_id_header`,
and change only the members present. `signature_secret` given as a string MUST replace the stored
signature secret; `"signature_secret": null` MUST remove it; when absent, the stored secret MUST stay
as it is. Changing `signature_header` MUST NOT change or remove the stored secret, and changing the
secret MUST NOT change `signature_header`. `event_id_header` given as a string (same rules as on
create) MUST set or replace the stored header name; `"event_id_header": null` MUST clear it; when
absent, it MUST stay as it is. Changing `event_id_header` MUST NOT change the signature settings or
any stored event. Any other member, and `status` `revoked`, MUST be rejected with `422`. On any
validation failure nothing MUST change. The response is `200` with the updated endpoint. Disabling
is reversible: an endpoint can move between `active` and `disabled` any number of times.
`updated_at` MUST change only when at least one stored value actually changes; setting
`signature_secret` to a string always counts as a change, and removing an absent secret or clearing
an absent `event_id_header` does not. `created_at` and `token_prefix` MUST never change. Unknown ids
MUST return `404` problem+json and malformed ids `422` problem+json.

#### Scenario: Rename
- **GIVEN** an active endpoint named `Stripe`
- **WHEN** a client sends `PATCH /api/v1/endpoints/{id}` with `{"name": "Stripe live"}`
- **THEN** the response status is `200` with `name` `Stripe live` and `status` `active`
- **AND** `updated_at` is later than before and `created_at` is unchanged

#### Scenario: Disable and re-enable
- **GIVEN** an active endpoint `E`
- **WHEN** a client sends `PATCH /api/v1/endpoints/E` with `{"status": "disabled"}`
- **THEN** the response status is `200` with `status` `disabled` and `revoked_at` `null`
- **WHEN** the client then sends `PATCH /api/v1/endpoints/E` with `{"status": "active"}`
- **THEN** the response status is `200` with `status` `active`

#### Scenario: Set a signature secret
- **GIVEN** an endpoint `E` without a signature secret
- **WHEN** a client sends `PATCH /api/v1/endpoints/E` with `{"signature_secret": "whsec-test-123"}`
- **THEN** the response status is `200` with `has_signature_secret` `true` and `signature_header` `X-Signature`
- **AND** `updated_at` is later than before

#### Scenario: Replace the signature secret
- **GIVEN** an endpoint `E` with signature secret `whsec-old-111`
- **WHEN** a client sends `PATCH /api/v1/endpoints/E` with `{"signature_secret": "whsec-new-222"}`
- **THEN** the response status is `200` with `has_signature_secret` `true` and `updated_at` later than before
- **AND** the stored secret, decrypted with `SECRETS_ENCRYPTION_KEY`, is `whsec-new-222`

#### Scenario: Remove the signature secret
- **GIVEN** an endpoint `E` with a signature secret and `signature_header` `X-Hub-Signature-256`
- **WHEN** a client sends `PATCH /api/v1/endpoints/E` with `{"signature_secret": null}`
- **THEN** the response status is `200` with `has_signature_secret` `false` and `signature_header` `X-Hub-Signature-256`
- **AND** `updated_at` is later than before

#### Scenario: Change the signature header only
- **GIVEN** an endpoint `E` with signature secret `whsec-test-123` and `signature_header` `X-Signature`
- **WHEN** a client sends `PATCH /api/v1/endpoints/E` with `{"signature_header": "X-Hub-Signature-256"}`
- **THEN** the response status is `200` with `signature_header` `X-Hub-Signature-256` and `has_signature_secret` `true`
- **AND** the stored secret, decrypted with `SECRETS_ENCRYPTION_KEY`, is still `whsec-test-123`

#### Scenario: Rename keeps the signature settings
- **GIVEN** an endpoint `E` with a signature secret and `signature_header` `X-Hub-Signature-256`
- **WHEN** a client sends `PATCH /api/v1/endpoints/E` with `{"name": "Renamed"}`
- **THEN** the response has `has_signature_secret` `true` and `signature_header` `X-Hub-Signature-256`

#### Scenario: Set the event id header
- **GIVEN** an endpoint `E` without an `event_id_header`
- **WHEN** a client sends `PATCH /api/v1/endpoints/E` with `{"event_id_header": "X-Event-Id"}`
- **THEN** the response status is `200` with `event_id_header` `X-Event-Id`
- **AND** `updated_at` is later than before

#### Scenario: Change the event id header
- **GIVEN** an endpoint `E` with `event_id_header` `X-Event-Id`, a signature secret and `signature_header` `X-Hub-Signature-256`
- **WHEN** a client sends `PATCH /api/v1/endpoints/E` with `{"event_id_header": "Webhook-Id"}`
- **THEN** the response status is `200` with `event_id_header` `Webhook-Id` and `updated_at` later than before
- **AND** `has_signature_secret` is `true` and `signature_header` is `X-Hub-Signature-256`

#### Scenario: Clear the event id header
- **GIVEN** an endpoint `E` with `event_id_header` `X-Event-Id`
- **WHEN** a client sends `PATCH /api/v1/endpoints/E` with `{"event_id_header": null}`
- **THEN** the response status is `200` with `event_id_header` `null`
- **AND** `updated_at` is later than before

#### Scenario: Rename keeps the event id header
- **GIVEN** an endpoint `E` with `event_id_header` `X-Event-Id`
- **WHEN** a client sends `PATCH /api/v1/endpoints/E` with `{"name": "Renamed"}` and then with `{"signature_secret": "whsec-test-123"}`
- **THEN** both responses have `event_id_header` `X-Event-Id`

#### Scenario: Empty body and same values are no-ops
- **GIVEN** an active endpoint named `Stripe` without a signature secret, with `signature_header` `X-Signature` and without an `event_id_header`
- **WHEN** a client sends `PATCH /api/v1/endpoints/{id}` with `{}`, then with `{"name": "Stripe", "status": "active", "signature_header": "X-Signature"}`, then with `{"signature_secret": null}`, then with `{"event_id_header": null}`
- **THEN** all four responses are `200` and `updated_at` equals its previous value

#### Scenario: Same event id header is a no-op
- **GIVEN** an endpoint `E` with `event_id_header` `X-Event-Id`
- **WHEN** a client sends `PATCH /api/v1/endpoints/E` with `{"event_id_header": "X-Event-Id"}`
- **THEN** the response status is `200` and `updated_at` equals its previous value

#### Scenario: Status revoked is not accepted by PATCH
- **GIVEN** an active endpoint `E`
- **WHEN** a client sends `PATCH /api/v1/endpoints/E` with `{"status": "revoked"}`
- **THEN** the response status is `422` problem+json with an `errors` item whose `loc` ends with `"status"`
- **AND** the endpoint is still `active`

#### Scenario: Invalid values rejected
- **WHEN** a client sends `PATCH /api/v1/endpoints/{id}` with `{"name": null}`, `{"name": ""}`, `{"status": null}`, `{"status": "paused"}`, `{"signature_header": null}`, `{"has_signature_secret": false}` or `{"token_prefix": "abcdefgh"}`
- **THEN** each response status is `422` problem+json and the stored endpoint is unchanged

#### Scenario: Update unknown endpoint
- **WHEN** a client sends `PATCH /api/v1/endpoints/6f1c3a7e-0000-4000-8000-000000000000` with `{"name": "X"}` and no such endpoint exists
- **THEN** the response status is `404` problem+json

#### Scenario: Update with malformed id
- **WHEN** a client sends `PATCH /api/v1/endpoints/not-a-uuid` with `{"name": "X"}`
- **THEN** the response status is `422` problem+json

## ADDED Requirements

### Requirement: The event id header is validated
`event_id_header` SHALL be either `null` or a string of 1 to 100 characters of the HTTP token
alphabet (letters, digits and ``!#$%&'*+-.^_`|~``); it is returned as it was given and matched
against request headers without regard to case. It MUST NOT be a header name whose value the system
stores redacted (see "Headers are stored filtered and redacted" in the `event-capture` capability:
`authorization`, `proxy-authorization`, `cookie`, `set-cookie`, `x-api-key`, or a name that,
lower-cased and with `_` read as `-`, contains `token`, `secret`, `password`, `passwd`, `api-key`,
`apikey` or `session`), because its value would otherwise be stored in clear as the event's
`external_event_id`. It MUST NOT be equal, without regard to case, to the endpoint's
`signature_header`, because a full signature would otherwise be stored as an id; this is checked
against the values the endpoint would have after the request, on create and on `PATCH`, whichever of
the two members the request changes. Invalid values MUST be rejected with `422` problem+json with an
`errors` item pointing at `event_id_header` when that member is in the request and otherwise at
`signature_header`, and MUST store or change nothing. A revoked endpoint's `event_id_header` MUST
NOT be changeable: any `PATCH` on it is rejected with `409` problem+json, as defined in "Revoke an
endpoint permanently".

#### Scenario: Invalid header name on create
- **WHEN** a client sends `POST /api/v1/projects/P/endpoints` with `name` `Stripe` and `event_id_header` `""`, `"X Event Id"`, `"X-Event-Id:"`, `12345` (a number) or a name of 101 characters
- **THEN** each response status is `422` problem+json with an `errors` item whose `loc` ends with `"event_id_header"`
- **AND** no endpoint is stored

#### Scenario: Header name of maximum length
- **WHEN** a client sends `POST /api/v1/projects/P/endpoints` with `name` `Stripe` and an `event_id_header` of exactly 100 letters
- **THEN** the response status is `201` with that `event_id_header`

#### Scenario: Sensitive header names are refused
- **WHEN** a client sends `POST /api/v1/projects/P/endpoints` with `name` `Stripe` and `event_id_header` `Authorization`, `cookie`, `X-Api-Key`, `X-Webhook-Token`, `X_Client_Secret` or `X-Session-Id`
- **THEN** each response status is `422` problem+json with an `errors` item whose `loc` ends with `"event_id_header"`
- **AND** no endpoint is stored

#### Scenario: Same name as the signature header on create
- **WHEN** a client sends `POST /api/v1/projects/P/endpoints` with `{"name": "Stripe", "event_id_header": "x-signature"}` or with `{"name": "GitHub", "signature_header": "X-Hub-Signature-256", "event_id_header": "X-Hub-Signature-256"}`
- **THEN** each response status is `422` problem+json with an `errors` item whose `loc` ends with `"event_id_header"`
- **AND** no endpoint is stored

#### Scenario: Event id header set to the stored signature header
- **GIVEN** an endpoint `E` with `signature_header` `X-Hub-Signature-256` and no `event_id_header`
- **WHEN** a client sends `PATCH /api/v1/endpoints/E` with `{"event_id_header": "x-hub-signature-256"}`
- **THEN** the response status is `422` problem+json with an `errors` item whose `loc` ends with `"event_id_header"`
- **AND** `E` still has `event_id_header` `null` and the same `updated_at`

#### Scenario: Signature header set to the stored event id header
- **GIVEN** an endpoint `E` with `event_id_header` `Webhook-Id` and `signature_header` `X-Signature`
- **WHEN** a client sends `PATCH /api/v1/endpoints/E` with `{"signature_header": "Webhook-Id"}`
- **THEN** the response status is `422` problem+json with an `errors` item whose `loc` ends with `"signature_header"`
- **AND** `E` still has `signature_header` `X-Signature` and the same `updated_at`

#### Scenario: Swapping both headers in one request is allowed
- **GIVEN** an endpoint `E` with `event_id_header` `Webhook-Id` and `signature_header` `Webhook-Signature`
- **WHEN** a client sends `PATCH /api/v1/endpoints/E` with `{"event_id_header": "X-Event-Id", "signature_header": "Webhook-Id"}`
- **THEN** the response status is `200` with `event_id_header` `X-Event-Id` and `signature_header` `Webhook-Id`

#### Scenario: Invalid value on update changes nothing
- **GIVEN** an endpoint `E` named `Stripe` with `event_id_header` `X-Event-Id`
- **WHEN** a client sends `PATCH /api/v1/endpoints/E` with `{"event_id_header": ""}`, with `{"event_id_header": "Bad Name"}` or with `{"name": "Renamed", "event_id_header": "X-Auth-Token"}`
- **THEN** each response status is `422` problem+json
- **AND** `E` still has `name` `Stripe`, `event_id_header` `X-Event-Id` and the same `updated_at`

#### Scenario: Revoked endpoint's event id header is frozen
- **GIVEN** endpoint `E` has `event_id_header` `X-Event-Id` and has been revoked
- **WHEN** a client sends `PATCH /api/v1/endpoints/E` with `{"event_id_header": null}` or `{"event_id_header": "Webhook-Id"}`
- **THEN** each response status is `409` problem+json
- **AND** a subsequent `GET /api/v1/endpoints/E` still shows `event_id_header` `X-Event-Id`
