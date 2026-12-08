## Why

Today the only thing that protects an ingest URL is the token in its path. Anyone who learns the URL
(a leaked log line at the provider, a proxy, a screenshot) can post events that are stored and
forwarded to every linked destination as if the provider had sent them. Webhook providers solve this
by signing each request with a shared secret; `docs/product.md` lists "Was the signature valid?" as
one of the questions the product answers, and `docs/security.md`, `docs/data-model.md` and
`docs/api.md` already describe the feature as arriving with this change.

Name and scope are taken as-is from `docs/roadmap.md`: a per-endpoint encrypted HMAC secret and
signature header, verification over the raw body bytes, `401` on mismatch.

## What Changes

- **Two new settings on an ingest endpoint**, accepted on create and on `PATCH`:
  - `signature_secret` — optional, write-only. When set, the endpoint verifies every ingest request.
    `"signature_secret": null` on `PATCH` removes it (verification off again).
  - `signature_header` — the request header that carries the signature, default `X-Signature`.
- **Two new members in every endpoint response**: `signature_header` and `has_signature_secret`
  (boolean). The secret itself is never returned, not even masked, not even in the create response.
- **The secret is stored encrypted** with Fernet, using the existing `app/crypto.py` and the existing
  `SECRETS_ENCRYPTION_KEY` (ADR-0005). No new setting.
- **Verification at ingest**, for endpoints that have a secret: scheme `hmac-sha256`, i.e. the
  header must carry `hex(HMAC_SHA256(secret, raw_body))`, optionally prefixed with `sha256=`. It is
  computed over the bytes exactly as received (ADR-0004), never over re-serialised JSON, and compared
  in constant time (`hmac.compare_digest`).
- **`401` problem+json when the signature is missing, malformed, repeated or wrong.** The response is
  the same in all four cases. No event is stored and no delivery is created.
- **Endpoints without a secret behave exactly as today**: no check, no header treated specially.
- **Fixed rejection order**: unknown / disabled / revoked token → the identical `404` of today (also
  for signed endpoints, whatever signature is sent); then the size limit → `413`; then the signature
  → `401`.
- **Stored events never carry a full signature.** On an endpoint with a secret, the stored value of
  the signature header is its first 8 characters followed by `…`. Secrets and signature values
  (received or expected) never appear in responses or logs.
- **Fail closed.** If the stored secret cannot be decrypted (the encryption key was changed), the
  request is refused with `500` and nothing is stored; it is never accepted unverified.
- **One migration** (`0008`): two columns on `ingest_endpoints` — `signature_secret_encrypted bytea
  NULL` and `signature_header varchar(100) NOT NULL DEFAULT 'X-Signature'`. Existing endpoints get no
  secret and the default header, so nothing changes for them.
- **No breaking change for senders.** For API clients, endpoint responses gain two members; a client
  that checks the exact key set must be updated (the frontend reads the OpenAPI contract).

Six decisions with real trade-offs are listed as Open Questions in `design.md`, each with options
and a recommendation. Specs and tasks assume the recommended options; nothing is implemented until
the developer confirms them.

Non-goals (explicitly out of scope):

- Provider-specific schemes (Stripe `t=…,v1=…`, GitHub, Slack, Svix), signed timestamps and
  tolerance windows, base64 signatures, other hash functions → `support-provider-signatures`
  (roadmap, possible future change).
- Protection against a captured, validly signed request being sent again. A signature without a
  timestamp cannot prevent that; `deduplicate-events` (next on the roadmap) covers provider retries,
  and timestamp tolerance belongs to `support-provider-signatures`.
- `event_id_header`, `external_event_id` and the `200 duplicate` response → `deduplicate-events`.
- Any change to deliveries, the worker or replay. The sender's headers are not forwarded today and
  still are not; a replay is an admin action on an already stored event and is not re-verified.
- Possible future changes noted, not done here: two active secrets during a rotation window
  (`MultiFernet`-style overlap for HMAC secrets); a server-generated secret; recording on each event
  whether it was verified (`signature_verified`); storing or counting rejected requests; signing the
  requests the worker sends to destinations; a signature-failure metric (with `add-metrics`);
  rate limiting of failed attempts (with `add-rate-limiting`); encryption key rotation.

## Capabilities

### New Capabilities
- `signature-verification`: how an ingest request is verified when its endpoint has a signature
  secret — the `hmac-sha256` scheme, raw-byte computation, what is rejected with `401` and what the
  rejection looks like, the order of the `404` / `413` / `401` checks, when a change of secret or
  header takes effect, the fail-closed case, and what is never exposed.

### Modified Capabilities
- `ingest-endpoints`: the endpoint representation gains `signature_header` and
  `has_signature_secret`; create and `PATCH` accept `signature_secret` and `signature_header`; new
  requirements for validating those settings and for keeping the secret write-only and encrypted.
- `event-capture`: a webhook is accepted only if it also passes signature verification when the
  endpoint requires it; the endpoint's signature header is stored truncated; `401` joins the ingest
  error responses that must not echo the token.

## Impact

- Code: `app/endpoints/models.py` (two columns, `has_signature_secret`), `app/endpoints/schemas.py`
  (request members, response members), `app/endpoints/service.py` (encrypt on create / update, clear
  on `null`); new `app/events/signatures.py` (pure verification function); `app/events/service.py`
  and `app/events/ingest.py` (verification step, `401`, OpenAPI response); `app/events/redaction.py`
  (truncation of the signature header). Nothing under `app/worker/`, `app/deliveries/` or
  `app/destinations/`. `app/crypto.py` and `app/config.py` are reused unchanged.
- Database: migration `0008` adds two columns to `ingest_endpoints`. No new table, index or enum.
- API: two request members and two response members on the endpoint routes; `401` on
  `POST /ingest/{token}`. No new route.
- Infra: none. No new dependency (`hmac` and `hashlib` are standard library), no new service, no new
  environment variable.
- Tests: unit tests for the verification function and the header truncation; integration tests for
  the endpoint settings (validation, secrecy, encryption at rest) and for ingest (accepted, every
  rejection, ordering with `404` / `413`, nothing stored, settings changes, logs).
- Docs: `docs/roadmap.md` (🟨 now, ✅ on archive); `docs/api.md` (ingest `401`, endpoint members,
  drop "arrives with `verify-signatures`"); `docs/data-model.md` (the two columns are now real);
  `docs/security.md` (exact rules as implemented: repeated header, hex case, order of checks,
  truncation only on signed endpoints, fail closed); `docs/architecture.md` (ingest sequence: where
  the check runs); `docs/testing.md` if a listed case changes; `scripts/v1_demo.py` / `README.md`
  only if the developer wants the demo to show a signed webhook. ADR-0004 and ADR-0005 are respected
  unchanged; one new ADR is proposed for the verification scheme and the order of checks
  (`docs/decisions/0010-hmac-signature-verification.md`).
