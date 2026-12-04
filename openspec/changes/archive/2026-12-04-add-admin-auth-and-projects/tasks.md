## 1. Kick-off

- [x] 1.1 Mark `add-admin-auth-and-projects` as 🟨 (in progress) in `docs/roadmap.md`

## 2. Configuration: `ADMIN_API_KEY`

- [x] 2.1 Add `admin_api_key: SecretStr` (required, min 32 chars via validator) to `Settings` in `app/config.py`
- [x] 2.2 Set a default `ADMIN_API_KEY` env var in `tests/conftest.py` (next to `DATABASE_URL`) and add `ADMIN_API_KEY` to the CI workflow env; confirm existing tests still pass
- [x] 2.3 Unit tests in `tests/unit/test_config.py`: missing key, key too short (value not in error), exactly 32 chars accepted, repr hides key, defaults applied with `DATABASE_URL` + `ADMIN_API_KEY`
- [x] 2.4 Verify `.env.example` placeholder is ≥32 chars (example file still loads)

## 3. Admin authentication

- [x] 3.1 Create `app/auth.py` with `HTTPBearer(auto_error=False)` and `require_admin` (bytes `hmac.compare_digest`, single `401` with `WWW-Authenticate: Bearer`, static detail)
- [x] 3.2 Create `app/api.py` with `api_router` (`prefix="/api/v1"`, `dependencies=[Depends(require_admin)]`) and include it in `create_app`
- [x] 3.3 Tests (`tests/integration/test_admin_auth.py` or unit with a stub route): valid key, lowercase `bearer`, missing header, wrong scheme, wrong key, empty credential, non-ASCII credential → `401` not `500`, all failures identical, health stays public
- [x] 3.4 Test: every route under `/api/v1` (enumerated from `app.routes`) returns `401` without a header
- [x] 3.5 Tests: wrong key not echoed in response; neither valid nor wrong key appears in captured logs (`caplog` at DEBUG)
- [x] 3.6 Test: `/openapi.json` declares the `http`/`bearer` scheme, every `/api/v1` operation references it, `/health` does not

## 4. Pagination helper

- [x] 4.1 Create `app/pagination.py`: `Cursor`, `encode_cursor`, `decode_cursor` (base64url JSON of `created_at` + `id`)
- [x] 4.2 Add `PageParams` dependency (`limit` 1..200 default 50, `cursor` decoded → `422` at `("query", "cursor")` without echo), `Page[T]` model, `paginate(...)` and `build_page(...)` (keyset on `(created_at, id)`, `limit + 1`)
- [x] 4.3 Unit tests: cursor round-trip keeps microseconds and UUID; malformed base64 and well-encoded-but-wrong-content both raise

## 5. Projects: model and migration

- [x] 5.1 Create `app/projects/models.py` (`Project`: uuid PK, `name` varchar(120), `description` text nullable, `created_at`/`updated_at` timestamptz default `now()`) and import it in `migrations/env.py`
- [x] 5.2 Generate the migration with `alembic revision --autogenerate -m "create projects"`, review it by hand (types, `server_default`, `pk_projects`, working `downgrade`)
- [x] 5.3 Apply with `alembic upgrade head` and verify downgrade/upgrade round-trip

## 6. Projects: API

- [x] 6.1 Create `app/projects/schemas.py`: `ProjectCreate`, `ProjectUpdate` (`extra="forbid"`, `name` not nullable when sent), `ProjectRead`
- [x] 6.2 Create `app/projects/service.py`: `create`, `get`, `list_page`, `update` (uses `model_fields_set`; bumps `updated_at` only on real change; commit + refresh)
- [x] 6.3 Create `app/projects/router.py` (POST `201`, GET list, GET by id, PATCH; `404` problem+json for unknown ids) and include it in `api_router`
- [x] 6.4 Integration tests — create: with description, name only, duplicate names, missing/empty/121-char/null name, 120-char name, unknown field rejected, response shape and UTC timestamps
- [x] 6.5 Integration tests — get: existing, unknown UUID → `404` problem+json, malformed id → `422`
- [x] 6.6 Integration tests — patch: rename bumps `updated_at` (not `created_at`), clear description, `{}` no-op, same values no-op, `name: null` → `422`, empty name → `422`, unknown field → `422`, unknown id → `404`, malformed id → `422`
- [x] 6.7 Integration test — unauthenticated `POST` with wrong key creates nothing

## 7. Pagination behaviour on projects

- [x] 7.1 Integration tests — list: newest first, empty list, default limit (51 rows → 50 + cursor), last page `next_cursor` null, walking pages 2/2/1, max limit 200
- [x] 7.2 Integration test — 5 projects inserted in one transaction (equal `created_at`), walk with `limit=2`: no duplicates, none missing, ordered by id desc
- [x] 7.3 Integration test — new project created between pages does not shift page 2
- [x] 7.4 Integration tests — `limit` 201 / 0 / `abc` → `422` at `limit`; malformed cursor → `422` at `cursor` without echo; well-encoded wrong-content cursor → `422`

## 8. Docs and quality gates

- [x] 8.1 Write ADR `docs/decisions/0007-keyset-cursor-pagination.md` (keyset on `(created_at, id)`, unsigned base64url JSON cursor, why the id tie-breaker)
- [x] 8.2 Update `docs/api.md`: `401` details (`WWW-Authenticate`, case-insensitive scheme), PATCH semantics (absent vs `null`), pagination limits and `422` cases
- [x] 8.3 Run `ruff check . --fix` and `ruff format .`; both clean
- [x] 8.4 Run full `pytest` against the test database; all green
- [x] 8.5 Check `/docs` manually: projects endpoints show request/response models and the Authorize (Bearer) button works
- [x] 8.6 Mark the change ✅ in `docs/roadmap.md` when archiving
