## Context

After `capture-events` the system has projects, ingest endpoints (`active`/`disabled`/`revoked`,
row-locked updates), events, the keyset pagination helper (`app/pagination.py`), the problem+json
handler (validation errors keep only `loc` and `msg`, never `input`) and the feature-module pattern.
Migrations go up to `0004` (events). Nothing makes outbound requests yet.

The docs already fix most of the shape of this change:

- `docs/data-model.md`: `destinations` (name, url, status, `timeout_ms` 1000–30000 default 10000,
  `max_attempts` 1–10 default 5, `auth_header_name`, `auth_header_value_encrypted`) and
  `endpoint_destinations` (composite PK, "same project checked in the service").
- `docs/security.md` + ADR-0006: the SSRF rules, run "on create/update and again before every
  attempt"; `ALLOW_PRIVATE_DESTINATIONS` (default `false`) and `ALLOWED_DESTINATION_PORTS`.
- `docs/security.md` + ADR-0005: secrets encrypted with Fernet (`SECRETS_ENCRYPTION_KEY`), write-only,
  exposed as `has_auth_header`.
- `docs/api.md`: create/list nested under `/projects/{project_id}`, item routes flat; links are
  `PUT`/`DELETE /endpoints/{endpoint_id}/destinations/{destination_id}` → `204`.
- `docs/domain.md`: destination states `active` ↔ `disabled`; no delete; linking never alters history.

Gaps found while preparing this change:

- `cryptography` is not a dependency yet.
- `.env.example` has `SECRETS_ENCRYPTION_KEY=change-me-fernet-key`, which is **not** a valid Fernet
  key: if the key becomes required and validated, the "example file loads" scenario would fail.
- `docs/architecture.md` puts `url_safety.py` under `app/worker/`, but the API is its first user.
- `.env.example` also lists `DEFAULT_DELIVERY_TIMEOUT_MS` / `DEFAULT_MAX_ATTEMPTS`, which no code reads.

## Goals / Non-Goals

**Goals:**
- A destination can only be saved if its URL points at a public `http(s)` service (or at the
  local `httpbin` with the dev flag), with the check written once and reusable by the worker.
- The auth header value is stored encrypted and is impossible to read back through the API or logs.
- Routes are project-scoped, idempotent and safe under concurrency.
- Reuse the endpoint patterns (schemas with `extra="forbid"`, PATCH semantics, pagination, `404`/`409`/`422`).

**Non-Goals:**
- Deliveries, the worker, the shared HTTPX client, idempotency headers (→ `deliver-events`).
- Re-validation before each attempt (→ `deliver-events` calls `url_safety` from here).
- Retries (→ `add-retries-and-dead-letter`), replay (→ `add-replay`), DNS pinning (→ future).
- Delete, key rotation, test-ping, several custom headers, status filter on lists.

## Decisions

### D1. One shared module: `app/url_safety.py`
The same rules must run in two processes: the API (create/update) and the worker (before every
attempt). Putting them in `app/worker/url_safety.py` (as `architecture.md` says) would make the API
import from the worker package; a top-level module that both import keeps the dependency direction
clean (`api → url_safety ← worker`), like `app/pagination.py`. `architecture.md` and `security.md`
are updated.

API (pure functions + one async resolver, so almost everything is unit-testable without network):

```python
class UrlRejected(ValueError):
    """`reason` is a short code (scheme_not_allowed, userinfo_not_allowed, port_not_allowed,
    host_not_resolvable, non_public_address, ...). Messages never include resolved IPs."""

def check_url_syntax(url: str, allowed_ports: frozenset[int]) -> SplitUrl   # rules 1–4, no I/O
def is_public_ip(ip: IPv4Address | IPv6Address) -> bool                      # unwraps IPv4-mapped; global, not multicast/reserved
async def resolve_host(host: str, port: int) -> list[IPAddress]              # DNS_TIMEOUT_SECONDS
async def validate_destination_url(url: str, *, allow_private: bool, allowed_ports: frozenset[int]) -> None
```

### D2. The validation rules, and why each exists
1. **Scheme `http`/`https`** — other schemes (`file:`, `gopher:`, `ftp:`) can read local files or
   speak raw TCP to internal services.
2. **No user info, no fragment, host required** — `https://user:pw@host` puts credentials in a place
   that ends up in logs and lists (credentials belong in the encrypted auth header); user info is
   also a classic parser-confusion trick (`http://good.com@evil.com`). A fragment is never sent over
   HTTP, so it only hides intent.
3. **No whitespace/control chars, ≤ 2048 chars** — avoids header/request-line injection and parser
   differentials between `urllib` and HTTPX.
4. **Port allow-list** — even a public host should not be used to probe SSH (22), Redis (6379), etc.
   Effective port = explicit port or 80/443 by scheme.
5. **Every resolved IP must be global** — the heart of SSRF protection. We do **not** try to parse
   the host as an IP ourselves and then special-case names: we hand *everything* to the resolver
   (`getaddrinfo`) and judge the addresses it returns. That automatically handles tricks such as
   `http://2130706433/` or `http://0x7f.1/` (both `127.0.0.1` for the C resolver), `localhost`, and
   names that point at `10.x`. **Every** address must be public, not just the first: an attacker can
   publish a name with one public and one private record, and the HTTP client may pick either.
   `ipaddress.ip_address(x).is_global` is false for loopback, RFC 1918, CGNAT `100.64/10`,
   link-local `169.254/16` (the cloud metadata service lives at `169.254.169.254`) and unspecified.
   It is **true** on Python 3.13 for multicast (`224.0.0.1`, `ff02::1`) and for some reserved ranges
   (the NAT64 form `64:ff9b::7f00:1` embeds `127.0.0.1`), so the check is
   `is_global and not is_multicast and not is_reserved`. IPv4-mapped IPv6 (`::ffff:127.0.0.1`) is
   unwrapped with `.ipv4_mapped` first, because some stacks connect to the embedded IPv4.

`ALLOW_PRIVATE_DESTINATIONS=true` skips only rule 5 (so `http://httpbin:8080` works in Compose);
rules 1–4 still apply because they are about the *shape* of the request, not the network.

### D3. Why validate at save time **and** before every attempt (DNS rebinding)
Saving gives the operator immediate feedback ("this URL will never work") and keeps obviously bad
data out of the DB. But DNS answers change: a name that resolved to `93.184.x.x` on Monday can
resolve to `127.0.0.1` on Tuesday (or within seconds, with a TTL of 0 — that is *DNS rebinding*).
So the save-time check alone is not a security boundary; the worker re-runs the same function
right before each attempt (`deliver-events`, dead-letter reason `destination_rejected`).

Even then there is a gap: our `getaddrinfo` and HTTPX's own resolution are two separate lookups,
and an attacker controlling the DNS server can answer differently each time. Closing it means
connecting to the IP we validated (`pin-outbound-connections`, future) plus egress firewall rules
in real deployments. ADR-0006 accepts this gap for V1; nothing changes here.

### D4. DNS resolution inside an async request
`socket.getaddrinfo` blocks; in an async app that would freeze the event loop for every request.
We use `await asyncio.get_running_loop().getaddrinfo(host, port, type=SOCK_STREAM)` (runs it in the
default thread pool) wrapped in `asyncio.timeout(DNS_TIMEOUT_SECONDS)` with a module constant of
`3` seconds. Timeout or `socket.gaierror` → `UrlRejected("host_not_resolvable")` → `422`
(see Open Question 2). A resolution that returns no addresses is treated the same.

Tests never hit real DNS: unit tests call `is_public_ip` / `check_url_syntax` directly, and
integration tests monkeypatch `resolve_host` with a fake table (`hooks.example.com → 93.184.215.14`,
`internal.example.com → 10.1.2.3`, …). IP-literal cases can use the real resolver (no network).

### D5. Transaction boundaries: resolve first, then touch the DB
Rule from CLAUDE.md: never hold a transaction open during slow external I/O. A DNS lookup can take
seconds, so the service validates the URL **before** its first query:

- create: validate URL → encrypt auth value → `session.get(Project)` → insert → commit.
- update: if `url` is present, validate it **before** `SELECT … FOR UPDATE`. Otherwise a slow or
  malicious DNS server would keep the destination row locked (and a pooled connection busy) for up
  to the timeout.

The session dependency only opens a transaction at the first statement, so "validate first" is
just a matter of call order. Failure behaviour: `UrlRejected` is raised before any write → nothing
stored; any later exception rolls back via the session dependency.

The `422` for a rejected URL must look like other validation errors (`errors: [{loc: ["body","url"],
msg: …}]`). The service raises `UrlRejected`; the router converts it into a `RequestValidationError`
(or a small helper in `app/errors.py` that builds the same problem body), with `msg` like
`"host resolves to a non-public address"`. The URL itself is not echoed (it may contain a query
token), and resolved IPs are never included (the error must not become a tool to map internal DNS).

### D6. The auth header: shape, encryption, never echoed
**Shape** (Open Question 1): `"auth_header": {"name": "Authorization", "value": "Bearer …"}` on
create/patch; `null` in PATCH removes it. Name and value always travel together, so a half-configured
header (name without value) is impossible by construction.

**Name rules:** HTTP token characters only (rejects spaces, `:` and CR/LF), ≤ 100 chars, and not a
header the worker sets itself (`Host`, `Content-Length`, `Content-Type`, `Transfer-Encoding`,
`Connection`, `User-Agent`, `Idempotency-Key`, `X-Webhook-Observatory-*`) — otherwise the operator
could break framing or spoof our idempotency headers. **Value rules:** 1–4096 chars, no control
characters (CR/LF would allow header injection when the worker sends it).

**Encryption** (`app/crypto.py`, ADR-0005):

```python
def _fernet() -> Fernet: return Fernet(get_settings().secrets_encryption_key.get_secret_value())
def encrypt_secret(plaintext: str) -> bytes: return _fernet().encrypt(plaintext.encode())
def decrypt_secret(token: bytes) -> str: return _fernet().decrypt(token).decode()  # used by the worker later
```

What Fernet gives us: AES-128-CBC with a random IV + HMAC-SHA256 over the ciphertext
(*authenticated* encryption). So (a) the same value encrypts differently each time (no "these two
destinations share a password" leak), and (b) a tampered or wrongly-keyed ciphertext fails with
`InvalidToken` instead of decrypting to garbage. The ciphertext goes into
`auth_header_value_encrypted bytea`. Why encryption and not hashing (as for ingest tokens): the
worker must *send* the value, so it must be recoverable; a DB dump alone is still useless without
the key, which lives only in the environment.

**Never echoed — how it is enforced, layer by layer:**
- `DestinationRead` has `auth_header_name` and `has_auth_header` (computed from
  `auth_header_value_encrypted is not None`); it has no value field, so leaking it would require
  changing a response model (and the tests would fail).
- The request schema types `value` as `SecretStr`: its `repr`/`str` is `**********`, so an accidental
  `logger.info(data)` or a traceback does not print it.
- The validation handler already drops `input`, so a rejected value is not echoed in `422` bodies.
- The plaintext exists only between parsing and `encrypt_secret`; it is never assigned to the ORM
  object.
- No partial masking (`Bear…alue`): with short secrets a few characters are a big share of the
  entropy, and the operator gains nothing from them — `has_auth_header` + the name are enough.

**Key settings:** `secrets_encryption_key: SecretStr`, required, validated by constructing
`Fernet(key)` in a field validator (error names the variable, never the value). `.env.example` gets a
real but obviously-fake Fernet key (generated once, labelled "local only"), tests/CI get their own.
See Open Question 3 for "required at startup" vs "only when used".

### D7. Settings added to `app/config.py`
| Setting | Type / default | Notes |
|---|---|---|
| `SECRETS_ENCRYPTION_KEY` | `SecretStr`, required | valid Fernet key; secret (not in repr, errors, logs) |
| `ALLOW_PRIVATE_DESTINATIONS` | `bool = False` | refused if `APP_ENV=production` (model validator) — Open Question 5 |
| `ALLOWED_DESTINATION_PORTS` | `frozenset[int]`, default `{80, 443, 8080, 8443}` | `NoDecode` + comma split like `CORS_ORIGINS`; each 1–65535 |

80 and 443 are in the default list rather than hard-coded "always allowed": one rule, and the docs'
"80, 443 or in the list" reads the same with the default. If the operator removes 80 from the list,
plain-`http` URLs without a port are rejected — intended.

`DEFAULT_DELIVERY_TIMEOUT_MS` / `DEFAULT_MAX_ATTEMPTS` are **not** added (Open Question 4): the
defaults are schema constants (`10000`, `5`) taken from `data-model.md`.

### D8. Tables and migration `0005`

```sql
CREATE TYPE destination_status AS ENUM ('active', 'disabled');

CREATE TABLE destinations (
    id                           uuid PRIMARY KEY,
    project_id                   uuid NOT NULL REFERENCES projects (id),
    name                         varchar(120) NOT NULL,
    url                          text NOT NULL,
    status                       destination_status NOT NULL DEFAULT 'active',
    timeout_ms                   integer  NOT NULL DEFAULT 10000,
    max_attempts                 smallint NOT NULL DEFAULT 5,
    auth_header_name             varchar(100) NULL,
    auth_header_value_encrypted  bytea NULL,
    created_at                   timestamptz NOT NULL DEFAULT now(),
    updated_at                   timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ck_destinations_timeout_ms_range   CHECK (timeout_ms BETWEEN 1000 AND 30000),
    CONSTRAINT ck_destinations_max_attempts_range CHECK (max_attempts BETWEEN 1 AND 10),
    CONSTRAINT ck_destinations_auth_header_pair
        CHECK ((auth_header_name IS NULL) = (auth_header_value_encrypted IS NULL))
);
CREATE INDEX ix_destinations_project_id_created_at_id
    ON destinations (project_id, created_at DESC, id DESC);

CREATE TABLE endpoint_destinations (
    endpoint_id    uuid NOT NULL REFERENCES ingest_endpoints (id),
    destination_id uuid NOT NULL REFERENCES destinations (id),
    created_at     timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT pk_endpoint_destinations PRIMARY KEY (endpoint_id, destination_id)
);
CREATE INDEX ix_endpoint_destinations_endpoint_id_created_at_destination_id
    ON endpoint_destinations (endpoint_id, created_at DESC, destination_id DESC);
CREATE INDEX ix_endpoint_destinations_destination_id ON endpoint_destinations (destination_id);
```

- **CHECK constraints** mirror the API ranges and the "name and value together" rule, so no bug or
  manual SQL can store a half auth header or a 0 ms timeout.
- **`max_attempts` is stored now** even though retries come later: it is part of the destination's
  configuration (`product.md`), and `deliver-events` snapshots it onto each delivery.
- **Listing index** matches the keyset query for project destinations (same as endpoints).
- **`endpoint_destinations`**: the composite PK makes "linked twice" impossible and backs
  `ON CONFLICT DO NOTHING`. The second index serves `GET /endpoints/{id}/destinations` ordered by link
  time; the `destination_id` index serves FK checks and the future "who routes to D" query.
  `deliver-events` will look up `WHERE endpoint_id = ?` on every ingest — covered by the PK prefix.
- **No `ON DELETE CASCADE`**: nothing is deleted in V1. Downgrade drops both tables, then
  `destination_status`. Revision `0005`, `down_revision = "0004"`; `migrations/env.py` imports
  `app.destinations.models`.

Alternative considered for the same-project rule: put `project_id` in `endpoint_destinations` with
composite FKs `(endpoint_id, project_id) → ingest_endpoints (id, project_id)` and the same for
destinations, so the DB enforces it. Correct, but needs extra unique constraints on both parent
tables and a redundant column. Not needed because `project_id` is **immutable** for both rows
(PATCH rejects it), so a check-then-insert in the service has no race: the answer cannot change
between the check and the insert. `data-model.md` already says "checked in the service".

### D9. Service and router

Module `app/destinations/` holds both destinations and routes (routes are a property of the
endpoint ↔ destination pair; a separate feature folder would be two files of glue).

- `create(session, project_id, data)`: validate URL (D5) → encrypt → project exists or
  `ProjectNotFound` → insert → commit → refresh.
- `get`, `list_page(project_id, params)`: like endpoints.
- `update(session, destination_id, data)`: validate URL if present → `SELECT … FOR UPDATE` →
  apply changed fields from `model_fields_set`; `auth_header` object → always new ciphertext and
  `updated_at` bump (we cannot compare against the stored value without decrypting, and re-encrypting
  is the honest signal that the secret was replaced); `auth_header: null` → clear both columns, bump
  only if one was set. Why lock: two concurrent PATCHes on `auth_header` must not mix one request's
  name with the other's value — with the row lock the second waits and sees the first's result.
- `link(session, endpoint_id, destination_id)`:

```sql
SELECT * FROM ingest_endpoints WHERE id = :endpoint_id FOR SHARE;   -- blocks a concurrent revoke
SELECT * FROM destinations     WHERE id = :destination_id;
-- 404 if either is missing, 409 if endpoint revoked, 422 if project_id differs
INSERT INTO endpoint_destinations (endpoint_id, destination_id)
VALUES (:endpoint_id, :destination_id)
ON CONFLICT (endpoint_id, destination_id) DO NOTHING;
```

  `ON CONFLICT DO NOTHING` makes the PUT idempotent and race-free: two concurrent links both
  succeed and exactly one row exists (a plain "SELECT then INSERT" would let both pass the SELECT
  and one would hit a PK violation → `500`). `FOR SHARE` on the endpoint makes "revoked endpoints
  have frozen routes" hold under concurrency: revoke takes `FOR UPDATE`, which conflicts with
  `FOR SHARE`, so either the link commits first or it sees `revoked`. Two links don't block each
  other (shared locks are compatible).
- `unlink`: same lookups/checks (404, 409) then `DELETE … WHERE endpoint_id = ? AND destination_id = ?`;
  0 rows deleted is still `204` (idempotent, also for cross-project pairs: nothing to delete).
- `list_linked(endpoint_id, params)`: `404` if endpoint missing; join `endpoint_destinations` →
  `destinations`, keyset over the link: `paginate(stmt, EndpointDestination.created_at,
  EndpointDestination.destination_id, params)` (the helper already takes any timestamp + UUID column
  pair), with the cursor built from the link row, not the destination's own `created_at`.

Router: `projects/{project_id}/destinations` (POST, GET), `destinations/{destination_id}` (GET,
PATCH) and `endpoints/{endpoint_id}/destinations[/{destination_id}]` (GET, PUT, DELETE, `204`
with `Response(status_code=204)`), all included in `api_router` so the admin dependency applies by
construction (the existing "every admin route is protected" test covers them). Errors:
`"Project not found."`, `"Destination not found."`, `"Endpoint not found."` (`404`);
`"Endpoint is revoked and its routes cannot be changed."` (`409`);
`"Endpoint and destination belong to different projects."` (`422`, no `errors` array — it is not a
single field's fault).

Auth before DNS: the admin dependency runs before the body is processed, so an unauthenticated
request never triggers a lookup (otherwise anyone could make the server resolve arbitrary names).

### D10. Logging
No new log lines carry URLs, header names/values or request bodies. If the service logs anything it
is `destination_id` / `endpoint_id` and the rejection *reason code* (`non_public_address`), useful
for spotting probing attempts without leaking the target.

### D11. No new ADR
ADR-0005 (Fernet) and ADR-0006 (URL safety) already cover the decisions. The module location (D1),
the unresolvable-host rule and the production guard are recorded in `security.md`/`architecture.md`.
An ADR is added only if the developer picks an option that contradicts ADR-0006 (e.g. accepting
unresolvable hosts) — then a short "ADR-0008: destination URL checks at save time" documents it.

## Risks / Trade-offs

- [DNS rebinding between save-time check and the worker's request] → re-check before every attempt
  (`deliver-events`); full fix is connection pinning (`pin-outbound-connections`). Documented gap.
- [Resolution in the request path makes create/update depend on DNS latency (up to 3 s)] → bounded by
  the timeout, runs outside any transaction or row lock, only on admin calls.
- [Losing `SECRETS_ENCRYPTION_KEY` makes auth headers unreadable] → by design (ADR-0005): the worker
  will fail those deliveries with a clear error; the operator re-enters the header via PATCH.
- [Requiring the key breaks existing `.env` files and CI] → `.env.example`, `tests/conftest.py`
  and the CI workflow are updated in the same change; the startup error names the variable and the
  dev-environment doc shows the one-liner to generate a key.
- [The destination URL may itself carry a secret (e.g. Slack incoming-webhook URLs)] → returned as-is
  for now (the operator needs to see/edit it). Masking/encrypting URLs is a possible future change.
- [Admin can still target any public host — the service is an "authorised" outbound proxy] →
  inherent to the product; the admin key is the trust boundary (ADR-0003).
- [`is_global` semantics change between Python versions] → pinned Python 3.13; unit tests list the
  concrete ranges we rely on, so a behaviour change shows up as a failing test.

## Migration Plan

1. `uv add cryptography`; rebuild the image.
2. Generate a key (`docs/dev-environment.md` one-liner) and set `SECRETS_ENCRYPTION_KEY` in `.env`;
   `.env.example` ships a valid fake one.
3. `docker compose run --rm api alembic upgrade head` creates `destination_status`, `destinations`,
   `endpoint_destinations` and indexes (`0005`).
4. Rollback: `alembic downgrade -1` drops both tables and the enum type; revert code. No data migration.

## Open Questions

Each has a recommendation; specs and tasks assume the recommended option. Tasks 1.1 confirms them.

**Resolved (2026-12-04):** the developer approved option A for all six questions.

1. **Shape of the auth header in requests.**
   - A. Nested object `"auth_header": {"name": "...", "value": "..."}`; `null` removes it in PATCH —
     **recommended**: name and value can never be half-set, one obvious way to clear it, and the
     response stays flat (`auth_header_name`, `has_auth_header`) as `docs/api.md` describes.
   - B. Flat members `auth_header_name` + `auth_header_value` with a cross-field validator ("both or
     neither"); clearing needs both set to `null`. Mirrors the DB columns, but PATCH has more edge
     cases (change name only? value only?).
2. **URL whose host does not resolve (or times out) at save time.**
   - A. Reject with `422` — **recommended**: immediate feedback for typos, and "we could not prove
     it is public" fails closed, which is the safe default for an SSRF check. Matches ADR-0006 as
     written ("resolve DNS and require every IP to be global").
   - B. Accept it and let the worker's per-attempt check decide (dead letter `destination_rejected`).
     Allows configuring a destination before its DNS exists, but the operator learns about the typo
     only after a webhook fails. Would need a small ADR note.
3. **`SECRETS_ENCRYPTION_KEY` required at startup?**
   - A. Required and validated for API and worker — **recommended**: fail fast with a clear message
     at boot instead of a `500` the first time someone adds an auth header; matches how
     `ADMIN_API_KEY` is handled. Cost: `.env.example`, tests and CI must provide one (done here).
   - B. Optional; validated if set; creating/updating a destination with `auth_header` returns
     `500`/`503` when missing. Fewer setup steps, but a misconfiguration surfaces late.
4. **Defaults for `timeout_ms` / `max_attempts`.**
   - A. Constants in the schema (`10000`, `5`, from `data-model.md`); remove `DEFAULT_DELIVERY_TIMEOUT_MS`
     and `DEFAULT_MAX_ATTEMPTS` from `.env.example` and `dev-environment.md` — **recommended**: fewer
     knobs, the per-destination value is already configurable, and the defaults are visible in OpenAPI.
   - B. Read them as validated settings (same ranges) and use them as schema defaults. More
     flexible, but the OpenAPI default then depends on the environment.
5. **`ALLOW_PRIVATE_DESTINATIONS=true` with `APP_ENV=production`.**
   - A. Refuse to start (error names the variable) — **recommended**: one line of validation that
     turns a dangerous copy-paste of the local `.env` into a loud failure.
   - B. Only document it (the docs already say "local only"). Simpler, but relies on discipline.
6. **Revoked endpoints and routes.**
   - A. Link and unlink on a revoked endpoint → `409`; listing still works — **recommended**:
     consistent with "revoked = read-only" (PATCH on a revoked endpoint is already `409`).
   - B. Allow unlinking (cleanup) but not linking. Harmless either way, since a revoked endpoint
     never receives events again.
