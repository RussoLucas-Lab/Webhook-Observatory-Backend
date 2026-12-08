## 1. Kick-off

- [x] 1.1 Confirm the six Open Questions in `design.md` with the developer (API shape of the settings, which settings judge an in-flight request, rejecting before the body is read, exact rejection response, repeated signature header, visibility of rejections / per-event flag); update specs, design and tasks if any answer differs from the recommendation
- [x] 1.2 Mark `verify-signatures` as 🟨 (in progress) in `docs/roadmap.md`
- [x] 1.3 Confirm nothing new is needed in the environment: `SECRETS_ENCRYPTION_KEY` is already required and set in `.env.example`, `tests/conftest.py` and CI; no `uv add`

## 2. Verification function (pure)

- [x] 2.1 Create `app/events/signatures.py` with `expected_signature(secret: str, body: bytes) -> bytes` and `is_valid_signature(secret: str, body: bytes, provided: bytes) -> bool` as in design D1 (HMAC-SHA256, UTF-8 key, optional `sha256=` prefix, case-insensitive hex, `hmac.compare_digest` on bytes)
- [x] 2.2 Unit tests `tests/unit/test_signatures.py`: the two known vectors from the spec (`whsec-test-123` over `{"type":"payment.succeeded"}` and over the empty body); prefix accepted; upper-case accepted; surrounding whitespace ignored; wrong secret, changed body, re-serialised JSON rejected; malformed values (empty, `sha256=`, `not-hex`, 63 digits, 66 digits, `sha1=` prefix, non-ASCII bytes) return `False` without raising; binary body

## 3. Model and migration

- [x] 3.1 Add `signature_secret_encrypted` (`LargeBinary`, nullable), `signature_header` (`String(100)`, `server_default="X-Signature"`) and the `has_signature_secret` property to `IngestEndpoint` in `app/endpoints/models.py` (design D2)
- [x] 3.2 Generate migration `0008` (`docker compose run --rm api alembic revision --autogenerate -m "add endpoint signature settings"`), set revision `0008` / `down_revision = "0007"`, review by hand: two `add_column` on `ingest_endpoints`, `signature_header` `NOT NULL` with `server_default`, downgrade drops both (docstring notes that it destroys stored secrets)
- [x] 3.3 Apply with `alembic upgrade head`; verify `downgrade -1` / `upgrade head` round-trips and that `alembic check` reports no pending operations

## 4. Endpoint settings (schemas and service)

- [x] 4.1 In `app/endpoints/schemas.py` add the `SignatureHeader` type (1–100 characters, HTTP token pattern) and a `signature_secret` validator (1–255 characters, no `Cc`/`Cs` characters) on a `SecretStr` field; add both members to `EndpointCreate` (`signature_secret: SecretStr | None = None`, `signature_header` default `X-Signature`) and to `EndpointUpdate` (`signature_header` not nullable via `_not_null`; `signature_secret` nullable = remove)
- [x] 4.2 Add `signature_header: str` and `has_signature_secret: bool` to `EndpointRead`; extend its docstring ("never add the signature secret here, not even masked")
- [x] 4.3 `app/endpoints/service.py::create`: encrypt the secret with `app.crypto.encrypt_secret` (plaintext never assigned to an ORM attribute) and store the header
- [x] 4.4 `app/endpoints/service.py::update`: exclude `signature_secret` from the generic diff; a string always replaces the ciphertext and counts as a change; `null` clears the column and counts only if a secret was stored; `signature_header` goes through the normal diff; revoked still raises before anything is applied (design D3, D8)
- [x] 4.5 Check `/docs`: `EndpointCreate` / `EndpointUpdate` show the two members, `EndpointRead` and `EndpointCreated` show `signature_header` and `has_signature_secret`, and no response model has a secret field

## 5. Endpoint settings tests (`tests/integration/test_endpoints.py`)

- [x] 5.1 "Endpoint representation": update the exact key set; default `signature_header` `X-Signature` and `has_signature_secret` `false`; endpoint created with a secret and `X-Hub-Signature-256` shows `true` and that header with the same keys
- [x] 5.2 "Create an endpoint with a one-time token": create with both settings, with a secret only, with `signature_secret: null`; `has_signature_secret: true` in the body → `422` and nothing stored; existing create scenarios still pass
- [x] 5.3 "Partially update an endpoint": set, replace (row decrypts to the new value), remove (header kept), change header only (secret still decrypts to the old value), rename keeps settings; `{}` / same values / `signature_secret: null` when absent leave `updated_at` unchanged; `signature_header: null` and `has_signature_secret` → `422`, unchanged
- [x] 5.4 "Signature settings are validated": invalid secrets on create (`""`, 256 characters, CR/LF, a number) → `422` with `loc` ending `signature_secret`, nothing stored; 255 characters → `201`; invalid header names (`""`, space, colon, `null`, 101 characters) → `422` with `loc` ending `signature_header`; invalid values on `PATCH` (also combined with a valid `name`) change nothing; rejected secret not echoed; revoked endpoint → `409` for `signature_secret: null` and for a header change, settings unchanged
- [x] 5.5 "The signature secret is write-only and encrypted": secret absent from create / get / list / patch / revoke bodies, no `signature_secret*` member; row has no plaintext and decrypts with `SECRETS_ENCRYPTION_KEY`; two equal secrets give different ciphertexts; removed secret → column is `NULL`; secret not in `DEBUG` logs on create and update

## 6. Ingest: verification and stored header

- [x] 6.1 Add `truncate_header(headers, name)` to `app/events/redaction.py` (first 8 characters + `…`; `[REDACTED]` left as it is; no-op when the header is absent) and unit tests in `tests/unit/test_redaction.py` (plain value, `sha256=` value, already redacted, absent, name matched case-insensitively)
- [x] 6.2 `app/events/service.py::store_event`: select `status`, `signature_secret_encrypted`, `signature_header` under the existing `FOR SHARE`; keep the status check first; when a secret is stored, find the signature header among the raw header pairs (exactly one occurrence), decrypt, verify with `is_valid_signature`, roll back and raise `SignatureRejected(reason)` on failure, `SignatureSecretUnreadable` on `InvalidToken`; on success call `truncate_header` on `event.headers` before the insert (design D5, D9, D10)
- [x] 6.3 Log `ingest.signature_rejected endpoint_id=… reason=…` (`INFO`) and `ingest.signature_secret_unreadable endpoint_id=…` (`ERROR`); no header value, secret, body or token in any record (design D11)
- [x] 6.4 `app/events/ingest.py`: pass `request.headers.raw` to `store_event`; map `SignatureRejected` → `HTTPException(401, "Signature verification failed.")` and `SignatureSecretUnreadable` → `HTTPException(500, "An unexpected error occurred.")`; add `401` (`ProblemDetail`, "Missing or invalid signature.") to the route's `responses`; update the module and function comments that describe the steps
- [x] 6.5 Check `/docs`: `POST /ingest/{token}` documents `202`, `401`, `404`, `405`, `413`

## 7. Ingest tests (`tests/integration/test_ingest_signatures.py`, plus `tests/integration/test_ingest.py` where noted)

- [x] 7.1 Helper `sign(secret, body, *, prefix=False, upper=False)` and a `signed_endpoint` helper that creates an endpoint with a secret (and optional header name)
- [x] 7.2 "Signed endpoints accept only requests with a valid signature": the literal vector from the spec → `202` and the stored body; `sha256=` prefix; upper-case hex; lower-case header name against `X-Hub-Signature-256`; empty body vector; signed event creates one `pending` delivery to a linked active destination
- [x] 7.3 "The signature is verified over the raw body bytes": odd-spacing JSON accepted and stored byte-exact; signatures of two re-serialised forms → `401`; binary body; query string and content type not part of the signature
- [x] 7.4 "Requests without a valid signature are rejected with 401": missing header (problem+json shape, `title` `Unauthorized`); other secret; changed body; each malformed value; two headers (one valid); signature only in another header; linked destination → no event and no delivery rows; four failure kinds give byte-identical bodies, the same `Content-Type` and no `WWW-Authenticate`; admin key in `Authorization` is not a signature
- [x] 7.5 "Endpoints without a signature secret are not verified": unsigned → `202`; bogus `X-Signature` → `202` and stored unchanged; in `test_ingest.py` add "No signature needed without a secret" and confirm every existing ingest test still passes untouched
- [x] 7.6 "Token and size checks come before the signature check": unknown token with a signature header → `404` byte-identical to without; disabled / revoked signed endpoints vs unknown token × (valid, wrong, no signature) → nine byte-identical `404`s and no event; oversized unsigned → `413`; oversized validly signed → `413`, nothing stored; exactly-the-limit body → `202` signed / `401` wrong; `GET` on a signed endpoint → `405`
- [x] 7.7 "Signature settings changes apply to every later request": set → unsigned `401`, signed `202`, the earlier unsigned event unchanged; replace → old secret `401`, new `202`; remove → unsigned `202`; header rename → old header `401`, new `202`; replay of an event stored before the secret was set → `201`
- [x] 7.8 In-flight change: start an unsigned ingest whose body stream is paused after the token lookup (same technique as the existing "revoked while the body is being received" test), set a secret through the admin API, complete the body → `401` and no event
- [x] 7.9 "An unreadable signature secret fails closed": write a ciphertext made with another Fernet key into the row → `500` problem+json with `instance` `/ingest/[REDACTED]`, no event, also with a signature valid for the original secret; then `PATCH` a new secret → `200` and a request signed with it → `202`
- [x] 7.10 "Secrets and signature values are never exposed by ingest": `401` body contains neither the secret, the sent value, the expected value nor the token; `DEBUG` capture including the access log over one accepted and one rejected request contains none of them; an `INFO` record `ingest.signature_rejected` names the endpoint id and a reason and no header value
- [x] 7.11 "Headers are stored filtered and redacted" (in `test_ingest.py` or the new file): signed endpoint stores `485030f4…` and the detail response does not contain `485030f49362e3fd`; prefixed value stored as 9 characters starting with `sha256=`; `X-Webhook-Secret-Signature` stored as `[REDACTED]`; endpoint without a secret keeps the full value
- [x] 7.12 "The ingest token is not exposed in responses or logs": the `401` body and headers do not contain the token and `instance` is `/ingest/[REDACTED]`

## 8. Docs

- [x] 8.1 Write `docs/decisions/0010-hmac-signature-verification.md` from the template (design D13), reflecting the answers to the Open Questions; add it to the ADR list in `docs/README.md` if one is kept there
- [x] 8.2 Update `docs/api.md`: ingest table gains `401` (missing or invalid signature, same response for every reason, order `404` → `413` → `401`); endpoint representation gains `signature_header` and `has_signature_secret`; create / `PATCH` accept `signature_secret` (write-only, `null` removes) and `signature_header` with their limits; remove "`401` bad signature with `verify-signatures`" and the signature half of the "arrive with" sentence (keep `event_id_header` → `deduplicate-events`)
- [x] 8.3 Update `docs/security.md` § HMAC signature verification and § Inbound payload handling: key is the UTF-8 secret, hex case-insensitive, a repeated header is rejected, uniform `401` without `WWW-Authenticate`, order of checks and why, settings apply once the `PATCH` returned, rotation has no overlap, fail closed on an unreadable secret, truncation only on endpoints with a secret and `[REDACTED]` wins, no replay protection (known gap)
- [x] 8.4 Update `docs/data-model.md` (`ingest_endpoints`: drop "Added by `verify-signatures`", state `NOT NULL DEFAULT 'X-Signature'` and "null = no verification") and `docs/architecture.md` (ingest sequence: the HMAC check runs inside the storing transaction, after the status re-check; code layout line for `events/` mentions `signatures.py`)
- [x] 8.5 Update `docs/testing.md` if a listed case changed, `docs/domain.md` (glossary line for the ingest endpoint: optional HMAC secret is real) and `README.md` (signature verification is no longer "to come"); ask the developer whether `scripts/v1_demo.py` should show a signed webhook (possible follow-up, not required)

## 9. Quality gates

- [x] 9.1 Run `docker compose run --rm api ruff check . --fix` and `docker compose run --rm api ruff format .`; both clean
- [x] 9.2 Run full `docker compose run --rm api pytest`; all green, and every scenario of the three delta specs (`signature-verification`, `ingest-endpoints`, `event-capture`) maps to a test from groups 2, 5, 6 and 7
- [x] 9.3 Security check against the `docs/security.md` checklist: grep the test output and captured logs for the test secrets and signature values; confirm no response model, log call or exception message can carry them
- [x] 9.4 Demo check with Compose: create an endpoint with `signature_secret`; send an unsigned request (`401`), a request with a wrong signature (`401`), and one signed from PowerShell or `openssl dgst -sha256 -hmac` (`202`); look at the event (`x-signature` truncated); rotate the secret and show the old signature now fails; remove the secret and show unsigned requests are accepted again
- [x] 9.5 Mark the change ✅ in `docs/roadmap.md` when archiving
