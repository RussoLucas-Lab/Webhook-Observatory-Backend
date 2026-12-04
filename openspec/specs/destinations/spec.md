# destinations Specification

## Purpose
How the admin API creates, reads and updates outbound destinations, which URLs it accepts and how it protects the auth header.
## Requirements
### Requirement: Destination representation
A destination SHALL be represented in admin responses as a JSON object with exactly the members
`id` (UUID), `project_id` (UUID), `name` (string), `url` (string), `status` (one of `active`,
`disabled`), `timeout_ms` (integer), `max_attempts` (integer), `auth_header_name` (string or
`null`), `has_auth_header` (boolean), `created_at` and `updated_at` (ISO 8601 timestamps with UTC
offset). `has_auth_header` MUST be `true` exactly when an auth header is configured, and
`auth_header_name` MUST be `null` exactly when it is not. All examples below assume a valid admin
key is sent and, unless stated otherwise, that `ALLOW_PRIVATE_DESTINATIONS` is `false` and that
host names used as public destinations (e.g. `hooks.example.com`) resolve only to public IP
addresses.

#### Scenario: Response shape
- **GIVEN** a destination exists without an auth header
- **WHEN** a client sends `GET /api/v1/destinations/{id}`
- **THEN** the body has exactly the keys `id`, `project_id`, `name`, `url`, `status`, `timeout_ms`, `max_attempts`, `auth_header_name`, `has_auth_header`, `created_at`, `updated_at`
- **AND** `created_at` and `updated_at` parse as timezone-aware ISO 8601 timestamps in UTC
- **AND** `auth_header_name` is `null` and `has_auth_header` is `false`

### Requirement: Create a destination
`POST /api/v1/projects/{project_id}/destinations` SHALL accept a JSON body with a required `name`
(string, 1 to 120 characters; not unique), a required `url` (string, 1 to 2048 characters, subject
to the URL safety rules), and optional `timeout_ms` (integer 1000 to 30000, default `10000`),
`max_attempts` (integer 1 to 10, default `5`) and `auth_header` (see the auth header requirement,
default none). Any other member (including `status`) MUST be rejected with `422`. On success it SHALL
store the destination with `status` `active` and respond `201` with the destination. `created_at`
MUST equal `updated_at` on creation. The stored `url` MUST be exactly the submitted string. An
unknown project MUST return `404` problem+json and a malformed project id `422` problem+json; in
both cases nothing is stored.

#### Scenario: Create with defaults
- **GIVEN** a project `P` exists
- **WHEN** a client sends `POST /api/v1/projects/P/destinations` with `{"name": "Orders service", "url": "https://hooks.example.com/orders"}`
- **THEN** the response status is `201`
- **AND** the body contains `project_id` `P`, `name` `Orders service`, `url` `https://hooks.example.com/orders`, `status` `active`, `timeout_ms` `10000`, `max_attempts` `5`, `auth_header_name` `null`, `has_auth_header` `false` and `created_at` equal to `updated_at`
- **AND** a subsequent `GET /api/v1/destinations/{id}` returns the same destination

#### Scenario: Create with all options
- **WHEN** a client sends `POST /api/v1/projects/P/destinations` with `{"name": "Billing", "url": "https://hooks.example.com:8443/billing?source=wo", "timeout_ms": 5000, "max_attempts": 3, "auth_header": {"name": "Authorization", "value": "Bearer s3cr3t-value"}}`
- **THEN** the response status is `201` with `timeout_ms` `5000`, `max_attempts` `3`, `auth_header_name` `Authorization` and `has_auth_header` `true`

#### Scenario: Unknown project
- **WHEN** a client sends `POST /api/v1/projects/6f1c3a7e-0000-4000-8000-000000000000/destinations` with a valid body and no such project exists
- **THEN** the response status is `404` problem+json
- **AND** no destination is stored

#### Scenario: Malformed project id
- **WHEN** a client sends `POST /api/v1/projects/not-a-uuid/destinations` with a valid body
- **THEN** the response status is `422` problem+json with an `errors` item whose `loc` ends with `"project_id"`

#### Scenario: Invalid name
- **WHEN** a client sends a create request whose `name` is missing, `""`, `null` or 121 characters long
- **THEN** each response status is `422` problem+json with an `errors` item whose `loc` ends with `"name"`

#### Scenario: Out-of-range numbers
- **WHEN** a client sends a create request with `timeout_ms` `999`, `timeout_ms` `30001`, `max_attempts` `0` or `max_attempts` `11`
- **THEN** each response status is `422` problem+json with an `errors` item whose `loc` ends with the offending member
- **AND** no destination is stored

#### Scenario: Boundary numbers accepted
- **WHEN** a client creates destinations with (`timeout_ms` `1000`, `max_attempts` `1`) and with (`timeout_ms` `30000`, `max_attempts` `10`)
- **THEN** both responses are `201` with those values

#### Scenario: Client cannot choose the status
- **WHEN** a client sends a create request that also contains `"status": "disabled"` or `"id": "…"`
- **THEN** the response status is `422` and no destination is stored

### Requirement: Destination URLs are validated against SSRF
The system SHALL accept a submitted `url` (on create, and on update when the `url` member is
present) only if all of these hold, and otherwise MUST respond `422` problem+json with
an `errors` item whose `loc` ends with `"url"` and store nothing:

1. the scheme is `http` or `https` (case-insensitive);
2. it has a host, and has no user info (`user:pass@`) and no fragment (`#…`);
3. it contains no whitespace or control characters and is at most 2048 characters long;
4. the effective port (the explicit port, or 80 for `http` and 443 for `https`) is 80, 443 or one
   of `ALLOWED_DESTINATION_PORTS`;
5. unless `ALLOW_PRIVATE_DESTINATIONS` is `true`: the host (an IP literal, in any notation the
   resolver accepts, or a name) resolves, and **every** address it resolves to is globally routable
   — loopback, private, carrier-grade NAT, link-local (including `169.254.169.254`), multicast,
   reserved and unspecified addresses are rejected, and IPv4-mapped IPv6 addresses are judged by
   their IPv4 address. A host that cannot be resolved (including a resolution timeout) is rejected.

`ALLOW_PRIVATE_DESTINATIONS=true` MUST skip only rule 5; rules 1 to 4 always apply. The error
message MUST NOT contain the resolved IP addresses.

#### Scenario: Scheme not allowed
- **WHEN** a client creates a destination with `url` `ftp://hooks.example.com/x`, `file:///etc/passwd`, `gopher://hooks.example.com` or `hooks.example.com/x` (no scheme)
- **THEN** each response status is `422` with an `errors` item whose `loc` ends with `"url"`
- **AND** no destination is stored

#### Scenario: User info rejected
- **WHEN** a client creates a destination with `url` `https://user:pass@hooks.example.com/x` or `https://user@hooks.example.com/x`
- **THEN** each response status is `422` at `url`

#### Scenario: Fragment, missing host and whitespace rejected
- **WHEN** a client creates a destination with `url` `https://hooks.example.com/x#frag`, `https:///x`, `https://hooks.example.com/a b` or a URL of 2049 characters
- **THEN** each response status is `422` at `url`

#### Scenario: Port not allowed
- **GIVEN** `ALLOWED_DESTINATION_PORTS` is `80,443,8080,8443`
- **WHEN** a client creates a destination with `url` `https://hooks.example.com:22/x` or `http://hooks.example.com:6379/`
- **THEN** each response status is `422` at `url`

#### Scenario: Allowed ports accepted
- **GIVEN** `ALLOWED_DESTINATION_PORTS` is `80,443,8080,8443`
- **WHEN** a client creates destinations with `url` `http://hooks.example.com/x`, `https://hooks.example.com/x` and `https://hooks.example.com:8443/x`
- **THEN** each response status is `201`

#### Scenario: Non-public IP literals rejected
- **WHEN** a client creates a destination with `url` `http://127.0.0.1/`, `http://10.0.0.5/`, `http://192.168.1.10/`, `http://172.16.0.1/`, `http://100.64.0.1/`, `http://169.254.169.254/latest/meta-data/`, `http://0.0.0.0/`, `http://[::1]/`, `http://[fd00::1]/` or `http://[::ffff:127.0.0.1]/`
- **THEN** each response status is `422` at `url`

#### Scenario: Alternative IP notations rejected
- **WHEN** a client creates a destination with `url` `http://2130706433/` or `http://0x7f.0.0.1/` (both mean `127.0.0.1` to the resolver)
- **THEN** each response status is `422` at `url`

#### Scenario: Name resolving to a private address rejected
- **GIVEN** the host `localhost` resolves to `127.0.0.1` and the host `internal.example.com` resolves to `10.1.2.3`
- **WHEN** a client creates destinations with `url` `http://localhost:8080/` and `https://internal.example.com/`
- **THEN** each response status is `422` at `url`
- **AND** the response body does not contain `10.1.2.3`

#### Scenario: One private address among public ones rejected
- **GIVEN** the host `mixed.example.com` resolves to `93.184.215.14` and `10.0.0.7`
- **WHEN** a client creates a destination with `url` `https://mixed.example.com/`
- **THEN** the response status is `422` at `url`

#### Scenario: Unresolvable host rejected
- **GIVEN** the host `does-not-exist.example.com` does not resolve (or resolution times out)
- **WHEN** a client creates a destination with `url` `https://does-not-exist.example.com/`
- **THEN** the response status is `422` at `url`

#### Scenario: Public host accepted
- **GIVEN** the host `hooks.example.com` resolves only to `93.184.215.14`
- **WHEN** a client creates a destination with `url` `https://hooks.example.com/orders`
- **THEN** the response status is `201`

#### Scenario: Development flag allows private hosts only
- **GIVEN** `ALLOW_PRIVATE_DESTINATIONS` is `true`
- **WHEN** a client creates destinations with `url` `http://httpbin:8080/status/200` and `http://127.0.0.1:8080/`
- **THEN** both responses are `201`
- **WHEN** the client creates destinations with `url` `ftp://httpbin/`, `http://user:pw@httpbin:8080/` or `http://httpbin:6379/`
- **THEN** each response status is `422` at `url`

### Requirement: The auth header value is write-only and encrypted
A destination SHALL have at most one optional auth header, given as `auth_header` with exactly the
members `name` and `value`. `name` SHALL be 1 to 100 characters of the HTTP token alphabet (letters, digits and
``!#$%&'*+-.^_`|~``) and MUST NOT be, compared case-insensitively, one of the headers the system
sets itself (`Host`, `Content-Length`, `Content-Type`, `Transfer-Encoding`, `Connection`,
`User-Agent`, `Idempotency-Key`) nor start with `X-Webhook-Observatory-`. `value` SHALL be 1 to
4096 characters and MUST NOT contain control characters (including CR, LF and NUL). Invalid values
MUST be rejected with `422` problem+json pointing at `auth_header` and store nothing. The value MUST
be stored only in encrypted form (decryptable with `SECRETS_ENCRYPTION_KEY`). No API response, error
message or log record MUST ever contain the value or any part of it; responses only expose
`auth_header_name` and `has_auth_header`.

#### Scenario: Value never returned
- **GIVEN** a destination was created with `auth_header` `{"name": "Authorization", "value": "Bearer s3cr3t-value"}`
- **WHEN** a client calls create (that response), get, list and patch (`{"name": "Renamed"}`) on it
- **THEN** no response body contains `s3cr3t-value` nor a member named `value` or `auth_header_value`
- **AND** every response has `auth_header_name` `Authorization` and `has_auth_header` `true`

#### Scenario: Stored encrypted
- **GIVEN** a destination was created with an auth header value `Bearer s3cr3t-value`
- **WHEN** the stored `destinations` row is read directly from the database
- **THEN** no column contains `s3cr3t-value`
- **AND** decrypting the stored value with `SECRETS_ENCRYPTION_KEY` yields `Bearer s3cr3t-value`

#### Scenario: Same value encrypts differently
- **GIVEN** two destinations are created with the same auth header value
- **WHEN** their stored encrypted values are read from the database
- **THEN** the two encrypted values differ

#### Scenario: Value not logged
- **GIVEN** log capture at `DEBUG` level
- **WHEN** a client creates a destination with an auth header value `Bearer s3cr3t-value` and then updates it to `Bearer n3w-s3cr3t`
- **THEN** no captured log record contains `s3cr3t-value` or `n3w-s3cr3t`

#### Scenario: Invalid auth header rejected without echo
- **WHEN** a client creates a destination with `auth_header` `{"name": "Authorization"}`, `{"name": "", "value": "x"}`, `{"name": "Bad Name", "value": "x"}`, `{"name": "Host", "value": "x"}`, `{"name": "x-webhook-observatory-attempt", "value": "x"}`, `{"name": "X-Token", "value": ""}`, `{"name": "X-Token", "value": "line1\r\nInjected: yes"}` or `{"name": "X-Token", "value": "v", "extra": 1}`
- **THEN** each response status is `422` problem+json with an `errors` item whose `loc` contains `"auth_header"`
- **AND** no response body contains the submitted `value`
- **AND** no destination is stored

### Requirement: Get a destination by id
`GET /api/v1/destinations/{destination_id}` SHALL return `200` with the destination, whatever its
status. A well-formed UUID that matches no destination MUST return `404` problem+json; a malformed
id MUST return `422` problem+json.

#### Scenario: Existing destination
- **GIVEN** a destination exists with id `D`
- **WHEN** a client sends `GET /api/v1/destinations/D`
- **THEN** the response status is `200` and the body is that destination

#### Scenario: Disabled destination is readable
- **GIVEN** destination `D` is disabled
- **WHEN** a client sends `GET /api/v1/destinations/D`
- **THEN** the response status is `200` with `status` `disabled`

#### Scenario: Unknown destination
- **WHEN** a client sends `GET /api/v1/destinations/6f1c3a7e-0000-4000-8000-000000000000` and no such destination exists
- **THEN** the response status is `404` problem+json

#### Scenario: Malformed destination id
- **WHEN** a client sends `GET /api/v1/destinations/not-a-uuid`
- **THEN** the response status is `422` problem+json with an `errors` item whose `loc` ends with `"destination_id"`

### Requirement: List the destinations of a project
`GET /api/v1/projects/{project_id}/destinations` SHALL return only the destinations of that
project, in every status, following the pagination contract (see the `pagination` capability):
newest first, `limit`/`cursor` parameters, `{items, next_cursor}` body and `422` on invalid
parameters. An unknown project MUST return `404` problem+json; a malformed project id MUST return
`422` problem+json.

#### Scenario: Newest first, scoped to the project
- **GIVEN** project `P` has destinations `A`, `B`, `C` created in that order and project `Q` has destination `X`
- **WHEN** a client sends `GET /api/v1/projects/P/destinations`
- **THEN** `items` lists `C`, `B`, `A` in that order and `next_cursor` is `null`
- **AND** `X` is not listed

#### Scenario: Disabled destinations are listed
- **GIVEN** project `P` has one active and one disabled destination
- **WHEN** a client sends `GET /api/v1/projects/P/destinations`
- **THEN** `items` contains both with their respective `status`

#### Scenario: Empty project
- **GIVEN** project `P` exists and has no destinations
- **WHEN** a client sends `GET /api/v1/projects/P/destinations`
- **THEN** the response status is `200` with `{"items": [], "next_cursor": null}`

#### Scenario: Walking pages
- **GIVEN** project `P` has 5 destinations
- **WHEN** a client sends `GET /api/v1/projects/P/destinations?limit=2` and follows `next_cursor` until it is `null`
- **THEN** it receives pages of 2, 2 and 1 items, all 5 destinations exactly once, newest first

#### Scenario: Invalid pagination parameter
- **WHEN** a client sends `GET /api/v1/projects/P/destinations?limit=201`
- **THEN** the response status is `422` with an `errors` item whose `loc` ends with `"limit"`

#### Scenario: Unknown project
- **WHEN** a client sends `GET /api/v1/projects/6f1c3a7e-0000-4000-8000-000000000000/destinations` and no such project exists
- **THEN** the response status is `404` problem+json

### Requirement: Partially update a destination
`PATCH /api/v1/destinations/{destination_id}` SHALL accept a JSON body with optional members `name`,
`url`, `timeout_ms`, `max_attempts` (same rules as on create, none of them `null`), `status` (only
`active` or `disabled`, not `null`) and `auth_header`, and change only the members present. A
present `url` MUST pass the URL safety rules again, even if it equals the stored value. `auth_header`
given as an object MUST replace the whole stored auth header (name and value); `"auth_header": null`
MUST remove it; when absent, the stored auth header MUST stay as it is. Any other member MUST be
rejected with `422`. On any validation failure nothing MUST change. The response is `200` with the
updated destination. `active` ↔ `disabled` is reversible any number of times. `updated_at` MUST
change only when a stored value changes; setting `auth_header` to an object always counts as a
change, and removing an absent auth header does not. `created_at` and `project_id` MUST never
change. Unknown ids MUST return `404` problem+json and malformed ids `422` problem+json.

#### Scenario: Change URL and timeout
- **GIVEN** a destination with `url` `https://hooks.example.com/a` and `timeout_ms` `10000`
- **WHEN** a client sends `PATCH /api/v1/destinations/{id}` with `{"url": "https://hooks.example.com/b", "timeout_ms": 2000}`
- **THEN** the response status is `200` with the new `url` and `timeout_ms` `2000`
- **AND** `updated_at` is later than before and `created_at` is unchanged

#### Scenario: Unsafe URL on update rejected
- **GIVEN** a destination with `url` `https://hooks.example.com/a`
- **WHEN** a client sends `PATCH /api/v1/destinations/{id}` with `{"url": "http://169.254.169.254/", "name": "New"}`
- **THEN** the response status is `422` at `url`
- **AND** the stored destination is unchanged (same `url` and `name`)

#### Scenario: Disable and re-enable
- **GIVEN** an active destination `D`
- **WHEN** a client sends `PATCH /api/v1/destinations/D` with `{"status": "disabled"}`
- **THEN** the response status is `200` with `status` `disabled`
- **WHEN** the client then sends `PATCH /api/v1/destinations/D` with `{"status": "active"}`
- **THEN** the response status is `200` with `status` `active`

#### Scenario: Replace the auth header
- **GIVEN** a destination with auth header `Authorization: Bearer old-s3cr3t`
- **WHEN** a client sends `PATCH /api/v1/destinations/{id}` with `{"auth_header": {"name": "X-Api-Key", "value": "n3w-s3cr3t"}}`
- **THEN** the response status is `200` with `auth_header_name` `X-Api-Key` and `has_auth_header` `true`
- **AND** decrypting the stored value yields `n3w-s3cr3t`

#### Scenario: Remove the auth header
- **GIVEN** a destination with an auth header
- **WHEN** a client sends `PATCH /api/v1/destinations/{id}` with `{"auth_header": null}`
- **THEN** the response status is `200` with `auth_header_name` `null` and `has_auth_header` `false`
- **AND** the stored encrypted value is gone

#### Scenario: Other updates keep the auth header
- **GIVEN** a destination with auth header `Authorization: Bearer s3cr3t-value`
- **WHEN** a client sends `PATCH /api/v1/destinations/{id}` with `{"name": "Renamed"}`
- **THEN** the response has `has_auth_header` `true` and decrypting the stored value still yields `Bearer s3cr3t-value`

#### Scenario: Empty body and same values are no-ops
- **GIVEN** an active destination named `Orders` with `timeout_ms` `10000` and no auth header
- **WHEN** a client sends `PATCH /api/v1/destinations/{id}` with `{}`, then with `{"name": "Orders", "status": "active", "timeout_ms": 10000}`, then with `{"auth_header": null}`
- **THEN** all responses are `200` and `updated_at` equals its previous value

#### Scenario: Invalid values rejected
- **WHEN** a client sends `PATCH /api/v1/destinations/{id}` with `{"name": null}`, `{"url": null}`, `{"status": null}`, `{"status": "paused"}`, `{"timeout_ms": null}`, `{"max_attempts": 0}` or `{"project_id": "…"}`
- **THEN** each response status is `422` problem+json and the stored destination is unchanged

#### Scenario: Update unknown destination
- **WHEN** a client sends `PATCH /api/v1/destinations/6f1c3a7e-0000-4000-8000-000000000000` with `{"name": "X"}` and no such destination exists
- **THEN** the response status is `404` problem+json

#### Scenario: Update with malformed id
- **WHEN** a client sends `PATCH /api/v1/destinations/not-a-uuid` with `{"name": "X"}`
- **THEN** the response status is `422` problem+json

### Requirement: Destination routes are admin-only
Every destination-management route SHALL live under `/api/v1` and therefore require the admin API
key (see the `admin-auth` capability). A request without valid credentials MUST NOT create, change
or reveal any destination, and MUST NOT trigger a DNS lookup of the submitted URL.

#### Scenario: Unauthenticated create has no effect
- **GIVEN** a project `P` exists
- **WHEN** a client sends `POST /api/v1/projects/P/destinations` with a valid body and a wrong key
- **THEN** the response status is `401`
- **AND** a subsequent authenticated `GET /api/v1/projects/P/destinations` returns no items

#### Scenario: Unauthenticated update has no effect
- **GIVEN** an active destination `D`
- **WHEN** a client sends `PATCH /api/v1/destinations/D` with `{"status": "disabled"}` and no `Authorization` header
- **THEN** the response status is `401` and `D` is still `active`

