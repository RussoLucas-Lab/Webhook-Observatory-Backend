## Why

The API has only `/health` today. Every later Phase 1 feature (ingest endpoints, events) hangs off a
project and lives under the admin API, so we first need the admin boundary (ADR-0003: a single
Bearer admin API key on `/api/v1`) and the `projects` resource, plus the cursor pagination that all
list endpoints will share.

## What Changes

- New required setting `ADMIN_API_KEY` (secret, at least 32 characters). The API refuses to start
  without a valid one. **BREAKING** for local setups: `.env` must define it (`.env.example` already lists it).
- New `/api/v1` router. Every route under it requires `Authorization: Bearer <ADMIN_API_KEY>`;
  missing, malformed or wrong credentials all get the same `401` problem+json with
  `WWW-Authenticate: Bearer`. `/health` (and the future `/ingest/{token}`) stay outside it.
  The OpenAPI document declares the Bearer security scheme.
- Projects resource: `POST /api/v1/projects` (`201`), `GET /api/v1/projects` (paginated),
  `GET /api/v1/projects/{project_id}`, `PATCH /api/v1/projects/{project_id}` (partial update of
  `name` / `description`).
- `projects` table + Alembic migration (as in `docs/data-model.md`).
- Shared cursor pagination: `?limit=&cursor=`, response `{ "items": [...], "next_cursor": ... }`,
  newest first, stable when many rows share the same `created_at`.

Non-goals (explicitly out of scope):

- `DELETE /projects`, workspaces, users, multiple keys, key rotation, rate limiting, audit log.
- Uniqueness of project names (two projects may have the same name).
- Database index for listing projects (the table stays tiny; see "possible future changes" in design).
- UUIDv7 ids (possible future change once on Python 3.14).

## Capabilities

### New Capabilities
- `admin-auth`: Bearer admin API key protecting every `/api/v1` route; uniform `401` behavior; key never exposed.
- `projects`: create, list, get and partially update projects; validation and `404` behavior.
- `pagination`: cursor-based list contract (`limit`, opaque `cursor`, `next_cursor`, ordering, stability, `422` on bad input) reused by every admin list endpoint.

### Modified Capabilities
- `app-configuration`: `ADMIN_API_KEY` becomes a required, validated, secret setting.

## Impact

- Code: `app/config.py` (new setting), `app/auth.py` (new dependency), `app/api.py` or equivalent
  (`/api/v1` router), `app/pagination.py` (new), `app/projects/{router,schemas,service,models}.py`
  (new), `app/main.py` (mount router), `migrations/env.py` (import models), new migration.
- Tests: `tests/conftest.py` must provide an admin key and auth headers; existing config tests need
  `ADMIN_API_KEY` in their environment. CI workflow env must define `ADMIN_API_KEY`.
- Docs: `docs/roadmap.md` status (🟨 → ✅ on archive), `docs/api.md` (401 details, `WWW-Authenticate`,
  PATCH semantics, pagination limits), possibly a new ADR for the pagination/cursor strategy.
- No new dependencies.
