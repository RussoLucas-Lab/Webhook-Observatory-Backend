## Why

The MVP can capture and inspect webhooks, but it cannot forward them anywhere. Phase 2 (V1 demo:
fail → retries → dead letter → fix URL → replay → success) needs **destinations**: HTTP URLs owned
by a project, plus **routes** saying which endpoint's events go to which destination. This change
creates and manages them safely, so `deliver-events` only has to create deliveries for linked
destinations and send them.

Destinations are the first place where user input makes the server send requests (SSRF risk) and
the first place where the app stores a secret it must later read back (the optional auth header).
Both concerns are settled here, before any outbound request exists.

## What Changes

- New admin resource **destinations**, owned by a project:
  - `POST /api/v1/projects/{project_id}/destinations` → `201`.
  - `GET /api/v1/projects/{project_id}/destinations` → cursor-paginated, newest first, all statuses.
  - `GET /api/v1/destinations/{destination_id}` → `200`.
  - `PATCH /api/v1/destinations/{destination_id}` → partial update of `name`, `url`, `status`
    (`active` ↔ `disabled`), `timeout_ms` (1000–30000, default 10000), `max_attempts` (1–10,
    default 5) and `auth_header`.
  - No delete: a destination is disabled instead (`docs/domain.md`).
- **URL safety validation** on create and on every update of `url`, in a shared module that the
  worker will reuse before every attempt (`deliver-events`): only `http`/`https`, host required, no
  user info, no fragment, port 80/443 or in `ALLOWED_DESTINATION_PORTS`, and every resolved IP must
  be public (loopback, private, link-local incl. `169.254.169.254`, etc. rejected) unless
  `ALLOW_PRIVATE_DESTINATIONS=true`. Rejection → `422` problem+json at `url`.
- **Optional auth header** (`auth_header: {"name", "value"}`) stored with the value **encrypted**
  (Fernet, `SECRETS_ENCRYPTION_KEY`, ADR-0005). Write-only: responses show `auth_header_name` and
  `has_auth_header`, never the value or any part of it.
- **Routes** (endpoint ↔ destination links):
  - `PUT /api/v1/endpoints/{endpoint_id}/destinations/{destination_id}` → link, idempotent, `204`.
  - `DELETE /api/v1/endpoints/{endpoint_id}/destinations/{destination_id}` → unlink, idempotent, `204`.
  - `GET /api/v1/endpoints/{endpoint_id}/destinations` → linked destinations, paginated.
  - Endpoint and destination must belong to the same project (`422` otherwise); a revoked endpoint
    cannot be linked or unlinked (`409`).
- New settings: `SECRETS_ENCRYPTION_KEY` (required, valid Fernet key, secret),
  `ALLOW_PRIVATE_DESTINATIONS` (default `false`, refused when `APP_ENV=production`),
  `ALLOWED_DESTINATION_PORTS` (default `80,443,8080,8443`). `.env.example` gets a valid (fake) Fernet key.
- Tables `destinations` and `endpoint_destinations` + Alembic migration `0005`.
- New dependency: `cryptography`.

Non-goals (explicitly out of scope):

- Creating deliveries, the worker sending requests, idempotency headers, the shared HTTPX client
  settings (timeouts, no redirects, `trust_env=False`) → `deliver-events`.
- Re-validating the URL before each attempt → `deliver-events` (it calls the module built here).
- Retries/backoff (`max_attempts` is only stored and validated here) → `add-retries-and-dead-letter`.
- Replay to a destination → `add-replay`.
- Closing the DNS-rebinding gap (connection pinning) → `pin-outbound-connections` (future).
- Hard delete, key rotation (`MultiFernet`), a "test destination" ping button, multiple custom
  headers per destination, status filter on lists, treating the URL itself as a secret (e.g. Slack
  webhook URLs carry a token). Possible future changes.

## Capabilities

### New Capabilities
- `destinations`: create, list, get and partially update destinations of a project; outbound URL
  safety rules; write-only encrypted auth header.
- `destination-routes`: link, unlink and list the destinations of an ingest endpoint, same-project
  rule, revoked-endpoint rule.

### Modified Capabilities
- `app-configuration`: new validated settings `SECRETS_ENCRYPTION_KEY` (required, secret),
  `ALLOW_PRIVATE_DESTINATIONS` and `ALLOWED_DESTINATION_PORTS`; "defaults applied" and the secret
  settings requirement include them; private destinations refused in production.

## Impact

- Code: `app/config.py` (three settings), new `app/crypto.py` (Fernet helpers), new
  `app/url_safety.py` (shared SSRF checks), new `app/destinations/{models,schemas,service,router}.py`
  (destinations and routes), `app/api.py` (include routers), `migrations/env.py` (import models),
  new migration `migrations/versions/2026_12_xx_0005_create_destinations.py`.
- Tests: unit tests for `url_safety` (resolution mocked), `crypto` and config; integration tests for
  every scenario; `tests/conftest.py` and CI must set a test `SECRETS_ENCRYPTION_KEY`.
- Dependencies: `uv add cryptography` (rebuild the image).
- Docs: `docs/roadmap.md` (🟨 now, ✅ on archive); `docs/api.md` (destinations/routes section:
  exact behaviour, `auth_header` shape, `409`/`422` rules); `docs/security.md` and
  `docs/architecture.md` (`url_safety` lives in `app/url_safety.py`, not `app/worker/`; unresolvable
  host rule; production guard); `docs/data-model.md` (`endpoint_destinations` index, CHECK
  constraints); `docs/dev-environment.md` and `.env.example` (valid fake Fernet key; settings this
  change does not read). No new ADR expected (ADR-0005 and ADR-0006 already cover the decisions).
