## Context

`POST /ingest/{token}` accepts anything sent to a valid, active token. This change lets an endpoint
also require a signature: proof that the sender knows a shared secret and that the body was not
changed on the way.

What exists today, checked against the code:

- `app/events/ingest.py::ingest` runs in three steps:
  1. `service.lookup_active_endpoint(session, hash_token(token))` — a first, read-only transaction
     that returns the endpoint id or `None` (→ `404`). It ends (`rollback`) before the body is read.
  2. `_read_body(request, limit)` — reads the stream with the size limit (→ `413`). No transaction
     is open while waiting for the sender.
  3. `service.store_event(session, event)` — a second transaction: `SELECT status … FOR SHARE` on
     the endpoint row (→ `404` if it is no longer `active`), `INSERT` the event, `INSERT … SELECT`
     the deliveries, `COMMIT`. The share lock conflicts with the `FOR UPDATE` that `PATCH` and
     revoke take in `app/endpoints/service.py::_get_for_update`; that is what makes "revocation
     wins over in-flight requests" true.
- `app/events/redaction.py::filter_headers(raw)` builds the stored headers from
  `request.headers.raw` (bytes pairs): lower-cased names, repeats joined with `, `, hop-by-hop
  dropped, sensitive names → `[REDACTED]`. It knows nothing about the endpoint.
- `app/crypto.py` has `encrypt_secret(str) -> bytes` and `decrypt_secret(bytes) -> str` (Fernet,
  key from `Settings.secrets_encryption_key`, validated at startup). `app/destinations` uses it for
  `auth_header_value_encrypted`: the request schema takes the value as `SecretStr`, the service
  encrypts it in a small helper (`_auth_columns`) and never puts the plaintext on an ORM object, the
  model exposes `has_auth_header` as a property, and "setting a value always counts as a change"
  because comparing would mean decrypting.
- `app/endpoints/service.py::update` applies a generic diff (`getattr(endpoint, field) != value`)
  over `model_dump(exclude_unset=True)`; `EndpointRead` is built with `from_attributes`.
- `app/errors.py`: every `HTTPException` becomes problem+json; `instance` is
  `/ingest/[REDACTED]` for ingest paths; validation errors keep only `loc` and `msg`, so a rejected
  secret is never echoed.
- `ingest_endpoints` has no signature columns yet. `docs/data-model.md` names them
  (`signature_secret_encrypted bytea`, `signature_header varchar(100)` default `X-Signature`) as
  "added by `verify-signatures`". Latest migration is `0007`.
- The worker does not forward the sender's headers (`delivery-dispatch`), and replay only inserts a
  delivery row. Neither reads endpoint settings.

Constraints: body stored and handled as raw bytes (ADR-0004); secrets the app must read back are
encrypted with Fernet under `SECRETS_ENCRYPTION_KEY` and are write-only in the API (ADR-0005);
PostgreSQL is the only stateful dependency (ADR-0001); unknown / disabled / revoked tokens get an
identical `404`; never log or return secrets or signature values (`CLAUDE.md` §8); config only via
`app/config.py`; no new dependency.

## Goals / Non-Goals

**Goals:**
- An endpoint with a secret stores and forwards only requests whose body was signed with that secret.
- Endpoints without a secret behave exactly as today, byte for byte.
- The existing `404` and `413` behaviour is unchanged, and a `401` reveals nothing a holder of the
  token could not already learn.
- The secret is unreadable from a database dump alone and never leaves the server again.
- The same guarantee for settings changes as for revocation: once the `PATCH` has returned, it applies.
- Verification is a pure function that can be unit-tested without a database or HTTP.
- No new setting, dependency or service; one small migration.

**Non-Goals:**
- Provider-specific schemes, timestamps and tolerance windows → `support-provider-signatures`.
- Replay-attack protection, two secrets at once during rotation, server-generated secrets, a
  per-event "verified" flag, storing or counting rejected requests, signing outbound deliveries,
  metrics, rate limiting. All noted as possible future changes in the proposal.

## Decisions

### D1. The scheme, as one pure function

`hmac-sha256`: the sender computes `HMAC-SHA256(key = secret, message = body)` and sends it as 64
hexadecimal digits in the header named by the endpoint's `signature_header`, optionally prefixed
with `sha256=`. The server computes the same value and compares.

New module `app/events/signatures.py` (pure, no I/O, standard library only):

```python
PREFIX = b"sha256="

def expected_signature(secret: str, body: bytes) -> bytes:
    """Lower-case hex HMAC-SHA256 of the body, as ASCII bytes."""
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest().encode()

def is_valid_signature(secret: str, body: bytes, provided: bytes) -> bool:
    candidate = provided.strip().removeprefix(PREFIX).lower()
    return hmac.compare_digest(expected_signature(secret, body), candidate)
```

- **Why HMAC and not `sha256(secret + body)`.** A plain hash of "secret then message" can be
  extended: knowing `sha256(secret + body)` an attacker can compute the hash of `secret + body +
  more` without the secret (length extension). HMAC is the construction designed to make a hash
  safe as a keyed MAC. It is in the standard library.
- **Why the key is the secret's UTF-8 bytes, as typed.** That is what generic senders and tools do
  (`openssl dgst -sha256 -hmac "$SECRET"`). Decoding the secret from base64 or hex first is a
  provider-specific convention → `support-provider-signatures`.
- **Why upper-case hex and the `sha256=` prefix are tolerated.** They are the two variations that
  occur in practice for this same scheme (GitHub sends `sha256=<hex>`). Lower-casing the candidate
  does not weaken anything: the expected value is fixed, and the comparison is still over all 64
  digits. Anything else (`sha1=…`, base64, wrong length, non-ASCII bytes) simply fails the
  comparison; there is no separate "is it well-formed?" branch to get wrong.

Alternative considered: a small registry of schemes (`signature_scheme` column) now. Rejected: one
scheme needs no column; the future change can add it with a default of `hmac-sha256`.

### D2. Schema and migration `0008`

```python
# app/endpoints/models.py
signature_secret_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary)   # Fernet token
signature_header: Mapped[str] = mapped_column(String(100), server_default="X-Signature")

@property
def has_signature_secret(self) -> bool:
    return self.signature_secret_encrypted is not None
```

```sql
-- upgrade
ALTER TABLE ingest_endpoints ADD COLUMN signature_secret_encrypted bytea;
ALTER TABLE ingest_endpoints ADD COLUMN signature_header varchar(100) NOT NULL DEFAULT 'X-Signature';
-- downgrade
ALTER TABLE ingest_endpoints DROP COLUMN signature_header;
ALTER TABLE ingest_endpoints DROP COLUMN signature_secret_encrypted;
```

- Both names and types are the ones `docs/data-model.md` already announces.
- `NULL` secret means "no verification". There is no separate `signature_enabled` flag: one column
  cannot disagree with itself, two could ("enabled but no secret").
- `signature_header` is `NOT NULL` with a default even when there is no secret. It is a plain
  setting, not a secret, so it can be shown and changed on its own, and an operator can add the
  secret later without re-stating the header.
- Adding a column with a constant default is a metadata-only change in PostgreSQL 11+: no table
  rewrite, existing rows read the default. Existing endpoints end up with no secret and
  `X-Signature`, which is exactly today's behaviour.
- No index: the columns are read only together with the row that the ingest path already fetches
  by primary key.
- No `CHECK`: unlike the destination auth header (name and value both set or both null), the header
  name is independent of the secret here.

### D3. API shape: two flat members, mirroring the destination auth header rules

Request (`app/endpoints/schemas.py`):

```python
SignatureHeader = Annotated[str, Field(min_length=1, max_length=100,
                                       pattern=r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")]

class EndpointCreate(BaseModel):
    name: EndpointName
    signature_secret: SecretStr | None = None      # validated: 1–255 chars, no control characters
    signature_header: SignatureHeader = "X-Signature"

class EndpointUpdate(BaseModel):
    name: EndpointName | None = None
    status: Literal["active", "disabled"] | None = None
    signature_header: SignatureHeader | None = None   # explicit null → 422 (existing _not_null rule)
    signature_secret: SecretStr | None = None         # the one member where null means "remove"
```

Response: `EndpointRead` gains `signature_header: str` and `has_signature_secret: bool` (read from
the model property through `from_attributes`). There is no response field for the secret, masked or
not, and the create response does not echo it either: the client just sent it.

Service (`app/endpoints/service.py`), same pattern as `destinations.service.update`:

- A helper turns `SecretStr | None` into the column value (`encrypt_secret(...)` or `None`). The
  plaintext is never assigned to an ORM attribute.
- `update` excludes `signature_secret` from the generic diff. If the member is present: a string
  always counts as a change (comparing would mean decrypting the old one, and Fernet output is
  random, so ciphertexts cannot be compared); `null` counts only if a secret was stored.
- Everything happens inside the existing `SELECT … FOR UPDATE` on the endpoint row, so a revoked
  endpoint still answers `409` before anything is looked at.

Why `SecretStr`: its `repr` and `str` print asterisks, so a logged or printed model cannot leak the
value. Why limits (1–255 characters, no control characters): every input has a size limit
(`docs/security.md` checklist), and control characters in a secret are almost always a paste
accident (a trailing newline) that would make every signature fail for a reason nobody can see.
There is no minimum strength rule: the secret is chosen by the provider, not by us.

`signature_header` accepts any HTTP token. It is not checked against a list of "silly" names
(`Content-Length`, `Host`): a wrong name only means every request is rejected, which the operator
sees at once; nothing is exposed. The shape itself is Open Question 1.

### D4. Encrypted, not hashed — and the same key as destinations

Ingest tokens are stored as SHA-256 hashes because the server only ever needs to answer "is this the
token?", which a hash can do. An HMAC secret is different: to check a signature the server must
**compute** `HMAC(secret, body)`, and that needs the secret itself. A hash of the secret is useless
for that. So the secret has to be recoverable, and the best available protection is reversible
encryption with a key that is not in the database (ADR-0005).

The existing `app/crypto.py` and `SECRETS_ENCRYPTION_KEY` are reused as they are. A second key would
add a setting and a failure mode and protect nothing more: both secrets live in the same database
and are read by the same process. Fernet also authenticates the ciphertext, so a tampered or
wrongly-keyed value raises `InvalidToken` instead of decrypting to garbage (see D10).

What this does and does not protect: a database dump, backup or SQL injection that reads
`ingest_endpoints` does not reveal the secret. Someone who has both the database and the process
environment has everything; that is the boundary ADR-0005 accepted.

### D5. Where the check runs: inside the storing transaction, in a fixed order

```text
1. TX1 (read-only):  SELECT id, status … WHERE token_hash = :hash        → 404 unless active
   (transaction ends)
2. no transaction:   read the body with the size limit                   → 413
3. TX2:              SELECT status, signature_secret_encrypted, signature_header
                     FROM ingest_endpoints WHERE id = :id FOR SHARE
                       status <> 'active'                                → ROLLBACK, 404
                       secret IS NOT NULL and signature not valid        → ROLLBACK, 401
                       secret cannot be decrypted                        → ROLLBACK, 500
                     INSERT event (signature header truncated, D9)
                     INSERT deliveries … FOR SHARE OF d
                     COMMIT                                              → 202
```

Steps 1 and 2 do not change at all. Step 3 is today's `store_event` with two more columns in the
`SELECT` it already runs and one in-memory check before the `INSERT`.

- **Why the token comes first (`404` before anything else).** The signature settings belong to an
  endpoint, so the endpoint must be known before a signature can be judged. More importantly, the
  `404` for unknown, disabled and revoked tokens must stay byte-identical: if a signed-but-revoked
  endpoint answered `401`, the difference between `404` and `401` would tell a stranger that a
  token once existed and was protected. With this order, a request that does not hold a valid,
  active token learns nothing new.
- **Why the size limit comes before the signature (`413` before `401`).** The signature covers the
  whole body, so it cannot be checked before the body has been read, and the body is only read up
  to the limit. An oversized request therefore never reaches the check. Hashing "the first N
  bytes" would verify nothing.
- **What a `401` reveals.** That the token is valid and active and the endpoint wants a signature.
  That is not an oracle worth worrying about: the same sender could already tell a valid token from
  an invalid one by getting `202` or `413` instead of `404`. The token is a 256-bit random value;
  knowing it is the precondition for seeing a `401` at all. What must not leak is *how* the
  signature failed (D7) or the expected value (D6, D11).
- **Why the check is in TX2 and not between steps 2 and 3.** To judge the request by the settings
  that are current when the event is stored. The `FOR SHARE` lock on the endpoint row conflicts
  with the `FOR UPDATE` of `PATCH`, so the two are serialised: either the ingest commits first (and
  was judged by the old settings, before the `PATCH` returned), or the `PATCH` commits first and
  the ingest, which was waiting, reads the new secret. This is the same mechanism that already
  makes revocation win over in-flight requests, extended by two columns. It is Open Question 2.
- **Is it acceptable to verify inside a transaction?** Yes. The rule is "never hold a transaction
  open during an outbound HTTP call", and more generally during any wait on someone else. Here
  there is no I/O at all between the `SELECT` and the `INSERT`: one Fernet decryption
  (microseconds) and one HMAC over at most `MAX_INGEST_BODY_BYTES` (a few milliseconds for 1 MiB).
  The lock is a share lock, so concurrent ingests to the same endpoint do not wait for each other;
  only a `PATCH` or revoke of that endpoint waits, for those milliseconds.
- **Cost of a rejected request.** One extra primary-key `SELECT` and a rollback compared with a
  design that rejects before TX2. The request had to present a valid token and upload its body
  first, exactly what an accepted request costs today minus the inserts.

Service interface (sketch; the route stays thin):

```python
class SignatureRejected(Exception):          # carries a reason code for the log: missing | repeated | mismatch
class SignatureSecretUnreadable(Exception):

async def store_event(session, event: Event, raw_headers: Sequence[tuple[bytes, bytes]]) -> Event | None
```

`ingest.py` builds the `Event` as today, passes `request.headers.raw`, and maps `None` → `404`,
`SignatureRejected` → `401`, `SignatureSecretUnreadable` → `500`. The service finds the signature
header among the raw pairs by comparing lower-cased names with `signature_header.lower()`; exactly
one occurrence is required (Open Question 5).

### D6. Comparing in constant time, in bytes

`==` on two strings stops at the first character that differs. Over many requests, an attacker who
can measure response times could in principle learn the expected signature one character at a time:
a guess whose first digit is right takes slightly longer to reject. `hmac.compare_digest` examines
every byte whatever the content, so the time does not depend on *where* the values differ. (It does
depend on their length, which is not a secret: a signature is always 64 digits.)

Two details that are easy to get wrong:

- `compare_digest` on `str` raises `TypeError` for non-ASCII characters, and a header value is
  attacker-controlled. Comparing **bytes** (the raw header value against the ASCII bytes of the
  hex digest) has no such case: any input is just "not equal".
- The comparison is done once, on the whole value. No early return for "wrong length" or "not hex":
  those shortcuts are harmless for security here but add branches and messages that D7 says must
  not exist.

The same function is already used for the admin key (`app/auth.py`), for the same reason.

### D7. One `401` for every failure

Missing header, empty value, malformed value, repeated header, wrong signature: the same response.

```json
{ "type": "about:blank", "title": "Unauthorized", "status": 401,
  "detail": "Signature verification failed.", "instance": "/ingest/[REDACTED]" }
```

- It goes through the single problem+json handler as `HTTPException(401, …)`; nothing new in
  `app/errors.py`.
- The detail does not name the header, the scheme or the reason. A legitimate sender debugging a
  setup has the operator's view for that (`signature_header` in the admin API, the reason code in
  the logs); an illegitimate one gets no hints. It also keeps the body independent of the
  endpoint's configuration.
- No `WWW-Authenticate` header (Open Question 4). There is no standard authentication scheme for
  "HMAC of the body in a custom header" to advertise, and the admin API's `Bearer` challenge would
  be wrong here.
- OpenAPI: `401: {"model": ProblemDetail, "description": "Missing or invalid signature."}` is added
  to the route's `responses`.

### D8. Changing, rotating and removing the secret

- **Set** (`PATCH {"signature_secret": "…"}` on an endpoint without one): verification is on for
  every request stored after the `PATCH` returns. Earlier events are not touched: they were
  accepted under the rules of their time and are the operator's history.
- **Rotate** (same request on an endpoint that has one): the new ciphertext replaces the old one in
  place. The old secret stops working at once; there is no overlap window. The practical order for
  a zero-loss rotation with a real provider is: change the secret at the provider and here as close
  together as possible, and rely on the provider's retries for the requests in between (they get
  `401`, which providers retry). An overlap of two accepted secrets is a possible future change.
- **Remove** (`"signature_secret": null`): the column is set to `NULL` — the ciphertext is erased,
  not kept "disabled" — and the endpoint goes back to accepting unsigned requests.
  `signature_header` is kept.
- **Change the header name**: applies to later requests like any other setting; the secret stays.
- **Revoked endpoint**: `PATCH` is `409` as for every other member; the row keeps whatever it had.
  It no longer matters for ingest (the token answers `404`).
- **`updated_at`** changes on set, rotate, real removal and a real header change, following the
  existing "only when a stored value changes" rule (D3).
- **Deliveries and replay** are untouched. A replay sends a stored event; whether its endpoint has
  a secret today is irrelevant, and the sender's signature header was never forwarded anyway.

### D9. The stored copy of the signature header

A full signature next to the exact body is a ready-made valid request: anyone who can read the event
(a database dump, a leaked export, the admin API) could send it again to the same endpoint, and it
is also the material an offline guess of a weak secret would be checked against. The operator, on
the other hand, only needs to see *that* a signature was sent and roughly which one. So for an
endpoint with a secret, the stored value is the first 8 characters plus `…`:

```python
# app/events/redaction.py — pure
def truncate_header(headers: dict[str, str], name: str) -> None:
    key = name.lower()
    if key in headers and headers[key] != REDACTED:
        headers[key] = headers[key][:8] + "…"
```

- Called by `store_event` only when the endpoint has a secret, after verification succeeded, on the
  dict that `filter_headers` produced. For an endpoint without a secret nothing changes ("exactly
  as today"), so a header that happens to be called `X-Signature` is stored as it is.
- `[REDACTED]` wins: a signature header whose name is sensitive by the existing rules
  (`X-Webhook-Secret-Signature`, `Authorization`) is fully redacted, not truncated. The stricter
  rule should never be weakened by configuration.
- 8 characters of hex are 32 of 256 bits: enough to tell two events apart by eye, useless for
  forging. With a `sha256=` prefix only one digit shows; that is accepted rather than adding a
  second rule (it is what `docs/security.md` specifies: "first 8 chars + `…`").
- Because a stored event on a signed endpoint always passed verification with exactly one header,
  the value being truncated is always the 64-digit (or 71-character) signature, never a joined
  list.

### D10. Fail closed when the secret cannot be read

If `decrypt_secret` raises `InvalidToken` (the row was written under another
`SECRETS_ENCRYPTION_KEY`, or was corrupted), the server cannot tell a good signature from a bad one.
There are two ways to be wrong: accept everything (verification silently off — the operator still
sees `has_signature_secret: true`) or reject everything. Rejecting is the safe failure: the request
gets `500` problem+json with the generic detail, nothing is stored, and one `ERROR` line names the
endpoint. `500` rather than `401` because the sender did nothing wrong and should retry: providers
retry on `5xx`, and the fix (re-entering the secret with `PATCH`, which only encrypts and never
decrypts) makes those retries succeed. The worker's equivalent for destinations is the
`auth_header_unreadable` dead letter.

### D11. Logging

| Event | Level | Fields |
|---|---|---|
| `ingest.signature_rejected` | `INFO` | `endpoint_id`, `reason` (`missing` \| `repeated` \| `mismatch`) |
| `ingest.signature_secret_unreadable` | `ERROR` | `endpoint_id` |

Never logged: the secret, the header value received, the expected value, the body, the token
(`CLAUDE.md` §8). The reason code is for the operator only; the response does not carry it (D7).
`INFO`, not `WARNING`: a rejection is triggered by the sender, and a noisy sender should not page
anyone. A counter belongs to `add-metrics`.

### D12. Failure behaviour, case by case

| Situation | Result |
|---|---|
| Unknown / disabled / revoked token, any signature | `404`, identical to today; no body read |
| Active endpoint, body over the limit, any signature | `413`; signature never looked at |
| Endpoint revoked or disabled while the body was uploading | `404` (status is checked before the signature in TX2) |
| Secret set or rotated while the body was uploading | judged by the new settings (D5) |
| Signature missing / malformed / repeated / wrong | rollback of TX2 (nothing was written), `401` |
| Secret unreadable | rollback, `500`, `ERROR` log |
| Database error while inserting event or deliveries | as today: `5xx`, neither stored; the valid signature gives no special treatment |
| Sender retries after a `401` or `500` | a new, independent request; nothing was stored, so nothing is duplicated |
| `PATCH` of the secret concurrent with an ingest | serialised by the row lock; each ingest is judged by exactly one version of the settings |

### D13. One new ADR

`docs/decisions/0010-hmac-signature-verification.md`: the generic scheme (HMAC-SHA256, hex, optional
`sha256=` prefix, key = UTF-8 secret), the order of checks (`404` → `413` → `401`) and why, uniform
`401`, verification under the endpoint row lock, immediate rotation without overlap, fail closed.
ADR-0004 (raw body) and ADR-0005 (Fernet) are applied, not changed. The ADR is written once the
Open Questions are answered, so it records the decisions actually taken.

## Risks / Trade-offs

- [A captured, validly signed request can be sent again by anyone who also holds the ingest URL:
  there is no timestamp in the signed content] → inherent in the generic scheme; out of scope by
  the roadmap. `deduplicate-events` will absorb exact provider retries; timestamp tolerance belongs
  to `support-provider-signatures`. Documented in `docs/security.md`.
- [Rotation has no overlap: requests signed with the old secret between the two config changes get
  `401`] → providers retry `4xx`/`5xx` deliveries; the window is as short as the operator makes
  it. Two secrets at once is a possible future change.
- [A weak, guessable secret gives weak protection, and we do not enforce strength] → the secret is
  normally generated by the provider; the stored event never holds a full signature to test guesses
  against (D9). A server-generated secret is a possible future change.
- [Losing or changing `SECRETS_ENCRYPTION_KEY` makes every signed endpoint answer `500` until its
  secret is re-entered] → fail closed by design (D10); already the documented consequence in
  ADR-0005. The log line names each affected endpoint.
- [`downgrade` of migration `0008` drops the column and with it every stored secret] → acceptable
  for a rollback of a just-deployed change; noted in the migration docstring.
- [HMAC of a 1 MiB body runs on the event loop inside TX2] → a few milliseconds, bounded by
  `MAX_INGEST_BODY_BYTES`; hashing a body that size is already cheaper than storing it. No thread
  offload.
- [A holder of the token can make the server read 1 MiB and hash it per request without knowing the
  secret] → the same holder can make it read *and store* 1 MiB per request on an unsigned endpoint
  today; rate limiting is `add-rate-limiting`.
- [The operator cannot see rejected requests in the API, only in logs] → nothing unauthenticated is
  stored, by design (`docs/security.md`: "no event stored"). Open Question 6.
- [Endpoint responses gain two members: a client asserting the exact key set breaks] → additive
  change; the frontend follows the OpenAPI document. The spec scenarios that list exact keys are
  updated in this change.
- [A misconfigured `signature_header` (typo) rejects everything] → visible immediately as `401`s
  with reason `missing` in the logs; fixed with one `PATCH`.
- [Timing-sensitive "settings changed while the body was uploading" test] → tested with a held
  lock / a paused body stream as the existing revoke-in-flight test does, not with sleeps.

## Migration Plan

1. Deploy the code with migration `0008` (`alembic upgrade head`). Additive columns with a default:
   the old code keeps working against the new schema, so the order of "migrate" and "restart" does
   not matter.
2. Nothing changes for existing endpoints (no secret → no verification).
3. To turn it on for an endpoint: `PATCH /api/v1/endpoints/{id}` with `signature_secret` (and
   `signature_header` if the provider does not use `X-Signature`).
4. Rollback: deploy the previous code (it ignores the columns). `alembic downgrade -1` is optional
   and destroys the stored secrets.

## Open Questions

Each has a recommendation; specs and tasks assume the recommended option. Task 1.1 confirms them
with the developer before any code is written.

1. **How are the signature settings sent to the API?**
   - A. Two flat members on the endpoint, `signature_secret` (write-only, `null` removes it) and
     `signature_header` (default `X-Signature`), with `has_signature_secret` and `signature_header`
     in responses — **recommended**. It is the shape `docs/data-model.md` and `docs/api.md` already
     describe (two columns, the header has its own default), and the header can be read and changed
     without re-sending the secret.
   - B. One nested object like the destination's `auth_header`:
     `"signature": {"secret": "…", "header": "X-Signature"}`, `null` removes both. Consistent with
     destinations and impossible to half-configure, but changing only the header name means
     re-sending the secret, and the header loses its independent default.
   - C. A sub-resource: `PUT /endpoints/{id}/signature-secret` and `DELETE …`. Makes "this is a
     secret operation" very explicit and keeps `PATCH` free of write-only members, but adds two
     routes and a second place where endpoint settings change.
   - If B or C is chosen: the three modified `ingest-endpoints` requirements, the validation
     requirement and D3 change; the data model can stay the same.
2. **Which settings judge a request that was already in flight when the secret changed?**
   - A. Verify inside the storing transaction, under the endpoint's share lock — **recommended**.
     One read of the settings, one check, and the guarantee "once the `PATCH` has returned, it
     applies", the same one revocation already has. Cost: a rejected request opens a second short
     transaction (one `SELECT`, rollback), and the HMAC runs while the share lock is held.
   - B. Read the secret in the first transaction (with the token lookup) and verify right after the
     body is read, before any second transaction. Simplest to follow and the cheapest rejection,
     but a request that looked up its token before a secret was set (and uploads slowly) is stored
     unverified afterwards; rotating has the same window with the old secret.
   - C. B, plus re-read the two columns under the lock in the storing transaction and verify again
     only if they changed. Cheap rejections *and* the strict guarantee, at the price of two code
     paths for the same check and a test for the rare one.
   - If B is chosen: drop the scenario "Secret set while the body is being received" and reword the
     requirement "Signature settings changes apply to every later request" to "requests that
     arrive after".
3. **Should a request with no signature header be rejected before its body is read?**
   - A. No: always `404`, then read the body (`413`), then `401` — **recommended**. One fixed
     order that is easy to state, test and document; an oversized request is always `413` whatever
     its signature. Cost: an unsigned request still makes the server read up to
     `MAX_INGEST_BODY_BYTES` before being refused.
   - B. Yes: if the endpoint has a secret and the header is absent (or repeated), answer `401`
     without reading the body. Saves bandwidth and time against senders that hold the token but
     not the secret. But the settings must then be read in the first transaction (which conflicts
     with option A of question 2), an oversized unsigned request gets `401` instead of `413`, and
     closing the connection with an unread body needs care.
   - If B is chosen: the requirement "Token and size checks come before the signature check" and
     its "Oversized unsigned request" scenario change.
4. **What exactly is the rejection response?**
   - A. `401` problem+json, the same body for every reason, no `WWW-Authenticate` header —
     **recommended**. `401` is what the roadmap, `docs/api.md` and `docs/security.md` say and what
     webhook senders expect. Strictly, RFC 9110 asks a `401` to carry a `WWW-Authenticate`
     challenge, but there is no registered scheme that describes "HMAC of the body in a custom
     header", and inventing one would mislead generic clients.
   - B. `401` with a made-up challenge, e.g. `WWW-Authenticate: Signature realm="ingest"`. Formally
     closer to the RFC; in practice no client understands it, and it advertises the mechanism to
     anyone probing.
   - C. `403 Forbidden`. No challenge header is required, but it contradicts every project doc and
     reads as "you are identified but not allowed", which is not the situation.
   - If C is chosen: every `401` in the specs, `docs/api.md`, `docs/security.md` and the roadmap
     line become `403`.
5. **The signature header appears more than once in a request.**
   - A. Reject (`401`), even if one of the values is valid — **recommended**. A request has one
     signature; two is either a broken proxy or an attempt to smuggle a second value past a check
     that only looks at the first. It also keeps the stored, truncated header unambiguous.
   - B. Accept if any value is valid. This is how some providers support secret rotation (they send
     one signature per active secret), but that belongs with provider schemes, and "any of N"
     gives an attacker N guesses per request.
   - C. Use the first value and ignore the rest. Simple, but which one is "first" can differ between
     proxies and servers, which is exactly the ambiguity to avoid.
6. **What does the operator see of rejected requests, and is verification recorded on stored events?**
   - A. Nothing is stored for a rejected request; one `INFO` log line with the endpoint id and a
     reason code. Stored events get no new field: on an endpoint with a secret, a stored event *is*
     a verified one — **recommended**. Smallest change, matches `docs/security.md` ("no event
     stored") and the data model as documented. Limits: rejections are visible only in logs until
     `add-metrics`, and for an event stored before the secret was set the API cannot say "this one
     was not verified".
   - B. A, plus a column `events.signature_verified boolean NOT NULL DEFAULT false`, shown in the
     event summary and detail. Answers "was the signature valid?" (`docs/product.md`) per event,
     also across later settings changes. Cost: a second migration step, and two `events`
     requirements with exact key sets must be modified (plus the frontend contract).
   - C. Store rejected requests too, flagged as rejected (and never forwarded). The best debugging
     view, but it stores unauthenticated data on an endpoint that asked for authentication, lets
     anyone with the URL fill the table, contradicts `docs/security.md`, and needs a rule for
     everything that reads events (lists, replay, retention).
   - If B is chosen: add the column to migration `0008`, modify "Event summary representation" and
     "Get event detail" in the `events` capability, and add a scenario for an event stored before
     the secret was set.
