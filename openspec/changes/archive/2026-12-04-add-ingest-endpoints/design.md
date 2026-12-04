## Context

After `add-admin-auth-and-projects` the admin API has projects, a router-level admin dependency
(`app/api.py`), the keyset pagination helper (`app/pagination.py`, ADR-0007) and a feature-module
pattern (`app/projects/`). The only tables are `projects` and `alembic_version` (migrations `0001`,
`0002`).

The docs already fix most of the shape of this change:

- `docs/security.md`: token = `secrets.token_urlsafe(32)`, stored as `sha256(token).hexdigest()` plus
  an 8-char `token_prefix`, shown once.
- `docs/domain.md`: `active ↔ disabled` (reversible), `active|disabled → revoked` (final).
- `docs/api.md`: create/list nested under `/projects/{project_id}`, get/patch/revoke flat under
  `/endpoints/{endpoint_id}`.
- `docs/data-model.md`: the full target `ingest_endpoints` table, including columns that belong to
  later changes (`signature_*`, `event_id_header`, `max_body_bytes`).
- `.env.example` and `docs/dev-environment.md` already list `PUBLIC_BASE_URL`, but `app/config.py`
  does not read it yet.

This change only *manages* endpoints. Nothing accepts webhooks yet; `capture-events` will look tokens
up by hash.

## Goals / Non-Goals

**Goals:**
- A token that cannot be guessed, is shown exactly once and is never recoverable from the DB, API or logs.
- A state model where "disabled" is a switch and "revoked" is a one-way door — also under concurrency.
- Reuse the projects patterns (schemas with `extra="forbid"`, PATCH semantics, pagination, `404`/`422`).
- A table ready for the ingest lookup (unique index on the hash).

**Non-Goals:**
- `POST /ingest/{token}`, size limits, `max_body_bytes` (→ `capture-events`).
- HMAC secret / header (→ `verify-signatures`), `event_id_header` (→ `deduplicate-events`).
- Token rotation, hard delete, status filter on the list, endpoint ↔ destination links.

## Decisions

### 1. Token format and generation
`token = secrets.token_urlsafe(32)` → 32 bytes from the OS CSPRNG, base64url without padding →
**43 characters** of `[A-Za-z0-9_-]`, ~256 bits of entropy.

- `secrets` (not `random`): `random` is a predictable PRNG; `secrets` uses `os.urandom`.
- Not derived from the endpoint id or a sequence: ids are visible in the admin API and logs; a token
  derived from them would be guessable.
- base64url: the token goes into a URL **path**, so it must not need percent-encoding.
- 256 bits is far beyond brute force: even at a billion guesses per second, finding *any* of a
  million live tokens takes ~10^53 years.

Alternative considered — a vendor prefix such as `whk_<random>` (like GitHub's `ghp_`): makes leaked
tokens recognisable by secret scanners and in logs. Not adopted now (docs fix the plain format, and
our `token_prefix` would then show mostly the constant `whk_`); see Open Question 1.

### 2. Why SHA-256 and not bcrypt/argon2
Passwords are hashed with *slow* functions (bcrypt, argon2) because humans pick low-entropy
passwords: an attacker who steals the hashes can try a dictionary of likely passwords, and slowness
makes each guess expensive. Our token is 256 random bits: there is no dictionary, and even a fast
hash cannot be inverted by guessing. So:

- **SHA-256 is enough** for confidentiality if the DB leaks: the attacker cannot recover tokens.
- It is **deterministic and unsalted**, which is exactly what makes the ingest lookup possible:
  `WHERE token_hash = sha256(presented_token)` hits a unique index in O(log n). A salted/slow hash
  would force us to load and check candidates one by one (and run a slow hash on every webhook).
- Hash input: the token's UTF-8 bytes; stored as lowercase hex, `char(64)` (as `data-model.md` says).
  Storing raw 32 bytes in `bytea` would halve the size; not worth diverging from the doc.

Helpers in `app/endpoints/tokens.py` (pure functions, unit-tested):

```python
TOKEN_BYTES = 32
PREFIX_LENGTH = 8

def generate_token() -> str: return secrets.token_urlsafe(TOKEN_BYTES)
def hash_token(token: str) -> str: return hashlib.sha256(token.encode()).hexdigest()
def token_prefix(token: str) -> str: return token[:PREFIX_LENGTH]
```

`capture-events` will import `hash_token` from here. (Comparing hashes in SQL via the unique index
means no `hmac.compare_digest` is needed at lookup; the timing of an index lookup on a hash does not
reveal anything useful about the token.)

**Why an 8-char prefix is safe to show:** it reveals 48 of 256 bits; the remaining ~208 bits are still
unguessable. It lets the operator match "the token in my Stripe dashboard" to a row in the list.

### 3. One-time disclosure
- The create response model `EndpointCreated(EndpointRead)` adds `token: str` and `ingest_url: str`.
  All other routes use `EndpointRead`, which has no such fields, so leaking them would require
  changing a response model (and the "token absent" tests would fail).
- The plaintext token lives only in local variables of the create request; it is never assigned to
  the ORM object, never logged, and not part of any exception message.
- `Cache-Control: no-store` on the `201` response so browsers/proxies don't keep a copy (set on the
  `Response` parameter in the router).
- Lost token → revoke and create a new endpoint. (Rotation is a possible future change.)

### 4. Building `ingest_url`: a `PUBLIC_BASE_URL` setting
`ingest_url = f"{settings.public_base_url}/ingest/{token}"`, with the setting normalised to no
trailing slash.

Options:
- **A. Explicit `PUBLIC_BASE_URL` setting (chosen).** Correct behind reverse proxies/tunnels
  (e.g. ngrok, where the admin calls `localhost` but senders must use the public host), and already
  listed in `.env.example` / `dev-environment.md`.
- B. Derive from `request.base_url`. Zero config, but wrong behind a proxy and driven by the
  client-controlled `Host` header (host-header injection pattern). Rejected.
- C. Return only the path `/ingest/{token}` and let the frontend prefix it. Pushes deployment
  knowledge to every client. Rejected.

Setting: `public_base_url: str = "http://localhost:8000"`, validated with a `field_validator`
(parse with `urllib.parse.urlsplit`: scheme `http`/`https`, host present, no userinfo/query/fragment;
strip trailing `/`). Not a secret. Added to the `app-configuration` spec; `.env.example` already has it.

### 5. URL layout and project scoping
Follow `docs/api.md`: collection routes nested under the parent, item routes flat.

| Route | Why |
|---|---|
| `POST/GET /projects/{project_id}/endpoints` | Creating/listing only makes sense within a project. |
| `GET/PATCH /endpoints/{endpoint_id}`, `POST /endpoints/{endpoint_id}/revoke` | The endpoint id is globally unique; nesting would force clients to know the project and add a "wrong project" error case. |

A separate `endpoints_router` (prefix `/endpoints`) holds item routes; collection routes live in the
same module on a router with prefix `/projects/{project_id}/endpoints`. Both are included in
`api_router`, so the admin dependency applies by construction (the existing "every admin route is
protected" test will cover them automatically).

**Missing project:** create and list first `session.get(Project, project_id)`; `None` → `404
"Project not found."`. The FK is the safety net. Why check explicitly instead of catching the FK
`IntegrityError`: clearer code and error, and for the list there is no insert to fail (an empty list
for a non-existent project would hide client bugs). Projects are never deleted, so there is no
check-then-insert race.

### 6. Table and migration `0003`
Only the columns this change uses; later changes add theirs (with their own migration, defaults and
tests). Adding `signature_secret_encrypted`, `event_id_header` or `max_body_bytes` now would create
columns with no behaviour, no validation and no tests.

```sql
CREATE TYPE endpoint_status AS ENUM ('active', 'disabled', 'revoked');

CREATE TABLE ingest_endpoints (
    id           uuid PRIMARY KEY,                              -- pk_ingest_endpoints, uuid4 in Python
    project_id   uuid NOT NULL REFERENCES projects (id),        -- fk_..., ON DELETE NO ACTION (projects are never deleted)
    name         varchar(120) NOT NULL,
    token_hash   char(64) NOT NULL,
    token_prefix varchar(8) NOT NULL,
    status       endpoint_status NOT NULL DEFAULT 'active',
    created_at   timestamptz NOT NULL DEFAULT now(),
    updated_at   timestamptz NOT NULL DEFAULT now(),
    revoked_at   timestamptz NULL,
    CONSTRAINT ck_ingest_endpoints_revoked_at_matches_status
        CHECK ((status = 'revoked') = (revoked_at IS NOT NULL))
);
CREATE UNIQUE INDEX uq_ingest_endpoints_token_hash ON ingest_endpoints (token_hash);
CREATE INDEX ix_ingest_endpoints_project_id_created_at_id
    ON ingest_endpoints (project_id, created_at DESC, id DESC);
```

- **Unique index on `token_hash`**: it is the ingest lookup path (next change) and also guarantees
  two endpoints can never share a token. A collision of two random 256-bit tokens is not a practical
  concern; if it ever happened the insert fails with `IntegrityError` → `500`, and the client retries.
  No retry loop: code for an event of probability ~2^-256 is noise.
- **CHECK constraint**: the DB itself guarantees "revoked ⇔ revoked_at set", so no bug can produce a
  revoked endpoint without a timestamp or vice versa.
- **Listing index** `(project_id, created_at DESC, id DESC)`: matches exactly the keyset query
  (`WHERE project_id = ? AND (created_at, id) < (?, ?) ORDER BY created_at DESC, id DESC`), and also
  serves as the index on the FK column. Cheap, and endpoints are listed per project in every demo.
- **Native enum vs `varchar + CHECK`**: see Open Question 3. The design assumes the native enum from
  `data-model.md`. Gotchas for the migration: `downgrade` must `DROP TYPE endpoint_status` after the
  table, and autogenerate may need `sa.Enum(..., name="endpoint_status")` reviewed by hand.
- `migrations/env.py` imports `app.endpoints.models`. Revision id `0003`, `down_revision = "0002"`.
- Test isolation: `_truncate_all` uses `Base.metadata.sorted_tables`, so the new table is truncated
  automatically (FK order handled by `CASCADE`).

### 7. Schemas
- `EndpointCreate`: `name: EndpointName` (`Field(min_length=1, max_length=120)`), `extra="forbid"`.
- `EndpointUpdate`: `name: EndpointName | None = None`, `status: Literal["active", "disabled"] | None = None`,
  `extra="forbid"`, plus a not-null validator for both (same trick as `ProjectUpdate`: field
  validators skip defaults, so they fire only for an explicit `null`). `"revoked"` fails the
  `Literal` → `422` at `status`, so revoking only happens through the dedicated action.
- `EndpointRead`: `id, project_id, name, token_prefix, status, created_at, updated_at, revoked_at`.
  Never `token_hash`.
- `EndpointCreated(EndpointRead)`: `+ token, ingest_url`.
- `EndpointStatus` as a Python `StrEnum` shared by model and schemas.

### 8. Service, transactions and the "revoke is final" guarantee
Each operation is one short transaction with no outbound I/O.

- `create(session, project_id, data, base_url)`: check project → generate token → insert
  `IngestEndpoint(token_hash=hash_token(t), token_prefix=token_prefix(t), ...)` → commit → refresh →
  return `(endpoint, token)`. The router builds `EndpointCreated`.
- `get`, `list_page(project_id, params)`: like projects, with `WHERE project_id = :pid`.
- `update` and `revoke` lock the row:

```sql
SELECT ... FROM ingest_endpoints WHERE id = :id FOR UPDATE;   -- session.get(..., with_for_update=True)
```

**Why the lock matters here (and didn't for projects):** "revoked is final" is an invariant *across
requests*. Without a lock, this interleaving un-revokes an endpoint:

1. PATCH `{"status": "active"}` reads the row: status `disabled`, OK to change.
2. Revoke reads, sets `revoked`, commits.
3. PATCH writes `status = 'active'` and commits → the revoked endpoint is live again
   (and the CHECK constraint would fail only because `revoked_at` is still set — we should not rely
   on that accident).

With `FOR UPDATE`, step 2 (or 1) waits until the other transaction commits and then reads the fresh
row, so PATCH sees `revoked` and returns `409`. The lock is held for microseconds (no I/O inside).

Alternative: a conditional `UPDATE ... WHERE id = :id AND status <> 'revoked' RETURNING *` and
interpret "0 rows" as `404` or `409` with a second query. Also correct, but splits one decision across
two statements; `FOR UPDATE` reads more naturally and matches how the worker will lock rows later.

- `update` logic: locked row → if `status == revoked` → raise `EndpointRevoked` (router maps to
  `409 "Endpoint is revoked and cannot be changed."`), even for `{}`; else apply only changed fields
  from `model_dump(exclude_unset=True)`, bump `updated_at = func.now()` only if something changed.
- `revoke` logic: locked row → if already revoked → return as-is (idempotent, nothing written);
  else `status = revoked`, `revoked_at = updated_at = func.now()` (same transaction → identical values).

Failure behaviour: any exception before commit rolls the transaction back (session dependency), so a
failed create stores nothing and a failed revoke leaves the endpoint as it was.

### 9. Router responses and errors
- `POST` create → `201`, `response_model=EndpointCreated`, header `Cache-Control: no-store`.
- `POST /revoke` → `200` with `EndpointRead` (it returns the resource, not `204`, so the client sees
  `revoked_at` without another request).
- `404` details: `"Project not found."` / `"Endpoint not found."`; `409` via `HTTPException(409, …)`
  rendered by the existing problem+json handler. Malformed UUIDs → `422` by path typing.
- No logging of request bodies or responses in this module. Logs, if any, carry `endpoint_id` only.

### 10. No new ADR
Token generation and hashing are already documented in `docs/security.md`; the state model in
`docs/domain.md`. The row-lock approach is a local implementation detail. An ADR is written only if
the developer changes the token format (Open Question 1).

## Risks / Trade-offs

- [Token in the URL path ends up in access logs, proxy logs and browser history] → inherent to
  "unique URL" webhooks (what most providers expect). Relevant from `capture-events` on, which must
  make sure uvicorn access logs / error logs don't print the raw path (`errors.py` already logs the
  route template). Noted as a requirement for that change, not solved here.
- [Lost token cannot be recovered] → by design; revoke + create. Rotation is a possible future change.
- [Unsalted hash: identical tokens would have identical hashes] → tokens are random and unique
  (unique index), so this reveals nothing.
- [Native enum is awkward to evolve (`ALTER TYPE … ADD VALUE` cannot run inside a transaction in
  older Postgres; removing values needs a type swap)] → the three states are stable per `domain.md`;
  see Open Question 3.
- [Revoked endpoints accumulate in lists] → acceptable at this scale; a `status` filter is a possible
  future change (Open Question 2).
- [`PUBLIC_BASE_URL` misconfigured → wrong `ingest_url` shown once] → validated at startup; the token
  is still correct, so the operator can build the URL by hand or revoke and recreate.

## Migration Plan

1. `docker compose run --rm api alembic upgrade head` creates the enum type, table and indexes (`0003`).
2. Optional: set `PUBLIC_BASE_URL` in `.env` (default works for local Compose).
3. Rollback: `alembic downgrade -1` drops the table **and** the enum type; revert the code. No data
   migration (new table).

## Open Questions

**Resolved (2026-12-04):** the developer approved the recommended option (A) for all five questions.
The options are kept below for reference.

1. **Token format.**
   - A. Plain `secrets.token_urlsafe(32)` as in `docs/security.md` — **recommended**: matches the
     docs, `token_prefix` stays informative.
   - B. Vendor prefix `whk_` + `token_urlsafe(32)` (secret-scanner friendly); `token_prefix` would
     then need ~12 chars to stay useful, and an ADR + `security.md`/`data-model.md` update.
2. **Revoked endpoints in the list.**
   - A. Listed with `status: revoked`, no filter — **recommended**: simplest, the frontend can grey
     them out, and events of revoked endpoints are still inspectable.
   - B. Hidden by default, `?include_revoked=true` to show them.
   - C. Generic `?status=` filter. (A filter can be added later without breaking A.)
3. **Status column type.**
   - A. PostgreSQL native enum `endpoint_status` — **recommended**: matches `data-model.md`, values
     are stable, DB rejects typos, and it is good practice for the later `delivery_status` enum.
   - B. `varchar(16)` + `CHECK (status IN (...))`: easier to evolve, no `DROP TYPE` in downgrade.
4. **Revoking an already revoked endpoint.**
   - A. `200` and unchanged (idempotent) — **recommended**: revoke is a "make sure it's dead"
     safety action; a client retrying after a timeout should not get an error.
   - B. `409`, consistent with "cancel a terminal delivery → `409`" in `docs/api.md`.
5. **PATCH on a revoked endpoint.**
   - A. Always `409`, even `{}` or a rename — **recommended**: "revoked = read-only" is one simple
     rule and makes the finality obvious.
   - B. Allow renaming (cosmetic), `409` only for `status`.
