## Why

Ingest endpoints exist and hand out a one-time URL, but nothing answers on that URL yet. This change
closes the MVP loop ("create endpoint → send webhook → inspect it"): the public ingest route stores
every accepted request byte-exact, and the admin API lets the operator list and inspect what arrived.
Deliveries come next (`deliver-events`) and build on the stored events.

## What Changes

- New public route `POST /ingest/{token}` (no admin key; the token is the credential):
  - looks the endpoint up by `sha256(token)`; unknown, disabled and revoked tokens get one identical
    `404` problem+json;
  - enforces a body size limit twice: early on `Content-Length`, and again while streaming the body
    (the header can lie or be absent) → `413` problem+json, nothing stored;
  - stores the raw body bytes, method, `Content-Type`, size, filtered + redacted headers and query
    parameters, source IP and `received_at`;
  - responds `202` with `{event_id, status: "accepted", received_at}` only after the commit;
  - re-checks the endpoint status inside the insert transaction, so a revoke that wins the race is
    never followed by an accepted event.
- Token hygiene on the ingest path: problem+json `instance` never contains the real token, and the
  Uvicorn access log prints `/ingest/[REDACTED]` (without query string) instead of the real path.
- New admin routes under `/api/v1` (admin key required):
  - `GET /events` → cursor-paginated list, newest first by `received_at`, filters `endpoint_id`,
    `project_id`, `from`, `to`; items are metadata only (no body, headers or query);
  - `GET /events/{event_id}` → metadata + headers + query parameters + body (`body` as text when it
    decodes as UTF-8, otherwise `body_base64`);
  - `GET /events/{event_id}/body` → the raw bytes with the original `Content-Type`, served with
    defensive headers (`nosniff`, `attachment`, sandbox CSP) because the content is attacker-controlled.
- `events` table + Alembic migration `0004`.
- New setting `MAX_INGEST_BODY_BYTES` (default `1048576`, must be positive). It is already listed in
  `.env.example`; this change makes the app read and validate it.

Deviation from `docs/data-model.md`: the per-endpoint `max_body_bytes` column is **not** added here.
One global limit is enough for the MVP, and a per-endpoint override would also change the
`ingest-endpoints` API (create/patch/representation). It becomes a possible future change
(see design, open question 1).

Non-goals (explicitly out of scope):

- Deliveries, the `deliveries` member of event detail, replay → `deliver-events`, `add-replay`.
- HMAC verification and the truncated `signature_header` → `verify-signatures`.
- `external_event_id`, the `200 duplicate` response and the `external_event_id` list filter →
  `deduplicate-events`.
- Per-endpoint `max_body_bytes`, methods other than `POST`, rate limiting, trusting
  `X-Forwarded-For`, retention/cleanup, structured `ingest.*` log events (→ `add-structured-logging`),
  metrics. Possible future changes.

## Capabilities

### New Capabilities
- `event-capture`: the public `POST /ingest/{token}` route — endpoint lookup, identical `404`, size
  limit (`413`), byte-exact body storage, header/query filtering and redaction, source IP, `202`
  response after commit, race with revocation, token kept out of responses and logs.
- `events`: admin read access to stored events — list with filters and cursor pagination, detail
  with text/base64 body, raw body download with safe headers.

### Modified Capabilities
- `app-configuration`: new validated setting `MAX_INGEST_BODY_BYTES` with a default; the "defaults
  applied" scenario includes it.

## Impact

- Code: `app/config.py` (`max_ingest_body_bytes`); new `app/events/{models,schemas,service,router,
  ingest,redaction}.py`; `app/main.py` (mount the public ingest router, install the access-log
  filter); `app/errors.py` (mask the token in `instance`); `app/api.py` (include events router);
  `migrations/env.py` (import models); new migration
  `migrations/versions/2026_12_04_0004_create_events.py`. Reuses `app/endpoints/tokens.py`
  (`hash_token`) and `app/pagination.py`.
- Tests: unit tests (redaction, header/query normalisation, config, access-log filter) and
  integration tests for every scenario, including a forced-interleaving test for ingest vs revoke.
- Docs: `docs/roadmap.md` (🟨 now, ✅ on archive); `docs/api.md` (ingest section: only `POST`,
  error bodies, `instance` masking; events section: filters, list item shape, body headers,
  `deliveries` arrives with `deliver-events`); `docs/data-model.md` (`max_body_bytes` deferred,
  `content_type` as `text`, list index without endpoint filter, storage shape of `headers` /
  `query_params`); `docs/security.md` (query-name normalisation for redaction, body download
  headers, access-log redaction). No new ADR expected: raw-body storage is ADR-0004.
- No new dependencies.
