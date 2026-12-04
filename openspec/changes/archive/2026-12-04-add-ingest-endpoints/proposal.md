## Why

Projects exist, but nothing can receive a webhook yet. The MVP demo ("create endpoint → send webhook →
inspect it") needs an **ingest endpoint**: a per-project resource that owns a unique, unguessable
URL. This change creates and manages those endpoints and their secret tokens, so the next change
(`capture-events`) only has to look a token up and store the request.

## What Changes

- New admin resource **ingest endpoints**, owned by a project:
  - `POST /api/v1/projects/{project_id}/endpoints` → `201`. The server generates a high-entropy
    token; the response includes `token` and `ingest_url` (`<PUBLIC_BASE_URL>/ingest/<token>`)
    **this one time only**, with `Cache-Control: no-store`.
  - `GET /api/v1/projects/{project_id}/endpoints` → cursor-paginated list (shared pagination
    contract), newest first, including disabled and revoked endpoints.
  - `GET /api/v1/endpoints/{endpoint_id}` → endpoint with `token_prefix` (to recognise it), never
    the token or its hash.
  - `PATCH /api/v1/endpoints/{endpoint_id}` → partial update of `name` and `status`
    (`active` ↔ `disabled`, reversible).
  - `POST /api/v1/endpoints/{endpoint_id}/revoke` → final; a revoked endpoint can never become
    active again and cannot be patched (`409`).
- Token storage: only `sha256(token)` (hex, unique) and an 8-character `token_prefix` are stored.
- `ingest_endpoints` table + Alembic migration `0003` with the columns this change needs (see
  design); no columns for features that later changes own.
- New setting `PUBLIC_BASE_URL` (http/https URL, default `http://localhost:8000`) used to build
  `ingest_url`. It is already listed in `.env.example`; this change makes the app read and validate it.

Non-goals (explicitly out of scope):

- `POST /ingest/{token}`, events, size limits, header redaction → `capture-events`.
- `max_body_bytes` per endpoint → `capture-events` (it is only meaningful once bodies are read).
- HMAC secret / `signature_header` → `verify-signatures`; `event_id_header` → `deduplicate-events`.
  Their columns and PATCH fields arrive with those changes.
- Endpoint ↔ destination links → `add-destinations`.
- Token rotation ("regenerate token"), hard delete, filtering lists by status, renaming tokens with a
  vendor prefix (e.g. `whk_…`). Possible future changes.

## Capabilities

### New Capabilities
- `ingest-endpoints`: create, list, get, partially update (name, active/disabled) and revoke ingest
  endpoints of a project; token generation, one-time disclosure, hashed storage and non-exposure.

### Modified Capabilities
- `app-configuration`: new validated setting `PUBLIC_BASE_URL` with a default; the "defaults applied"
  scenario includes it.

## Impact

- Code: `app/config.py` (`public_base_url`), new `app/endpoints/{models,schemas,service,router,tokens}.py`,
  `app/api.py` (include router), `migrations/env.py` (import models), new migration
  `migrations/versions/2026_12_xx_0003_create_ingest_endpoints.py`.
- Tests: new unit tests (token helpers, config) and integration tests for every scenario;
  `tests/conftest.py` truncation already covers new tables.
- Docs: `docs/roadmap.md` (🟨 now, ✅ on archive); `docs/api.md` (endpoint section: exact
  behaviour, which PATCH fields arrive in later changes, `409` on revoked, revoke idempotency);
  `docs/data-model.md` (note which `ingest_endpoints` columns are added by later changes, CHECK
  constraint, listing index); `docs/architecture.md` (code layout says `security.py`, real module is
  `app/auth.py`; token helpers live in `app/endpoints/tokens.py`). No new ADR expected (token
  hashing is already documented in `docs/security.md`); one is added only if the developer picks a
  different token format.
- No new dependencies.
