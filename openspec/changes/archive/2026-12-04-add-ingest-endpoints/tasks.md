## 1. Kick-off

- [x] 1.1 Confirm the Open Questions in `design.md` with the developer (token format, revoked in list, enum type, revoke idempotency, PATCH on revoked); update spec/design if any answer differs from the recommendation
- [x] 1.2 Mark `add-ingest-endpoints` as 🟨 (in progress) in `docs/roadmap.md`

## 2. Configuration: `PUBLIC_BASE_URL`

- [x] 2.1 Add `public_base_url: str = "http://localhost:8000"` to `Settings` in `app/config.py` with a validator (http/https, host required, no userinfo/query/fragment, trailing `/` stripped)
- [x] 2.2 Unit tests in `tests/unit/test_config.py`: default value in "Defaults applied", path prefix with trailing slash normalised, invalid values (`ftp://…`, no scheme, userinfo, query) fail naming `PUBLIC_BASE_URL`
- [x] 2.3 Verify `.env.example` value still loads ("Example file loads")

## 3. Token helpers

- [x] 3.1 Create `app/endpoints/__init__.py` and `app/endpoints/tokens.py` with `generate_token`, `hash_token`, `token_prefix` (design §2)
- [x] 3.2 Unit tests `tests/unit/test_tokens.py`: token length ≥ 43 and URL-safe alphabet, two tokens differ, `hash_token` equals known SHA-256 hex vector, prefix is the first 8 chars

## 4. Model and migration

- [x] 4.1 Create `app/endpoints/models.py`: `EndpointStatus` (`StrEnum`) and `IngestEndpoint` (columns, FK, CHECK constraint, unique index on `token_hash`, listing index) as in design §6; import it in `migrations/env.py`
- [x] 4.2 Generate migration `0003` (`alembic revision --autogenerate -m "create ingest endpoints"`), rename revision id to `0003` / `down_revision = "0002"`, review by hand: enum type, CHECK, both indexes, `downgrade` drops table then `endpoint_status` type
- [x] 4.3 Apply with `alembic upgrade head`, then verify `downgrade -1` / `upgrade head` round-trip

## 5. Schemas and service

- [x] 5.1 Create `app/endpoints/schemas.py`: `EndpointCreate`, `EndpointUpdate` (`status: Literal["active","disabled"]`, not-null validators, `extra="forbid"`), `EndpointRead` (no `token_hash`), `EndpointCreated` (+ `token`, `ingest_url`)
- [x] 5.2 Create `app/endpoints/service.py`: `create` (project check, token generation, returns endpoint + plaintext token), `get`, `list_page` (scoped by project, keyset pagination), with `ProjectNotFound` handling
- [x] 5.3 Add `update` and `revoke` to the service using `SELECT … FOR UPDATE` (`with_for_update=True`); `update` raises `EndpointRevoked` on revoked rows; `revoke` is idempotent and sets `revoked_at = updated_at = now()`

## 6. Router

- [x] 6.1 Create `app/endpoints/router.py`: project-scoped router (`POST`/`GET /projects/{project_id}/endpoints`) and item router (`GET`/`PATCH /endpoints/{endpoint_id}`, `POST /endpoints/{endpoint_id}/revoke`); create sets `Cache-Control: no-store` and builds `ingest_url` from settings; `404`/`409` via `HTTPException`
- [x] 6.2 Include both routers in `api_router` (`app/api.py`); confirm the existing "every admin route is protected" test now covers them and passes

## 7. Integration tests (`tests/integration/test_endpoints.py`)

- [x] 7.1 Representation: response shape (exact keys, UTC timestamps, `revoked_at` null on active)
- [x] 7.2 Create: token + `ingest_url` + `Cache-Control: no-store`, prefix matches token, trailing-slash base URL, unique tokens with same name, 120-char name OK
- [x] 7.3 Create errors: unknown project `404` (nothing stored), malformed project id `422`, invalid names (`{}`, `""`, `null`, 121 chars) `422` at `name`, `token`/`status` in body `422`
- [x] 7.4 Secrecy: token absent from get/list/patch/revoke responses (and no `token`/`ingest_url`/`token_hash` keys); DB row has no plaintext token and hash = SHA-256 hex; token not in captured `DEBUG` logs
- [x] 7.5 Get: existing `200`, revoked still readable, unknown `404`, malformed id `422` at `endpoint_id`
- [x] 7.6 List: newest first and scoped to project, all statuses listed, empty project, walking pages 2/2/1, `limit=0` → `422`, unknown project `404`
- [x] 7.7 Patch: rename bumps `updated_at` only; disable → re-enable; `{}` and same values are no-ops; `status: revoked` → `422`; invalid values → `422` unchanged; unknown `404`; malformed `422`
- [x] 7.8 Revoke: from active, from disabled, `updated_at == revoked_at`, idempotent (same timestamps), PATCH `status: active` / rename / `{}` on revoked → `409` and unchanged; unknown `404`; malformed `422`
- [x] 7.9 Concurrency: re-enable PATCH and revoke run concurrently (two sessions / `asyncio.gather`) → final status `revoked` (repeat a few times)
- [x] 7.10 Auth: unauthenticated create stores nothing; unauthenticated revoke leaves endpoint `active`

## 8. Docs and quality gates

- [x] 8.1 Update `docs/api.md` (ingest endpoints section): exact create/list/get/patch/revoke behaviour, `Cache-Control: no-store`, `409` on revoked, revoke idempotency, revoked endpoints listed; note that signature/event-id/`max_body_bytes` PATCH fields arrive with their own changes
- [x] 8.2 Update `docs/data-model.md` (`ingest_endpoints`): mark which columns are added by `capture-events` / `verify-signatures` / `deduplicate-events`, add the CHECK constraint and the `(project_id, created_at DESC, id DESC)` index
- [x] 8.3 Update `docs/architecture.md` code layout: `app/auth.py` (not `security.py`) and `app/endpoints/tokens.py` for token helpers
- [x] 8.4 Run `ruff check . --fix` and `ruff format .`; both clean
- [x] 8.5 Run full `pytest` against the test database; all green
- [x] 8.6 Check `/docs` manually: endpoint operations show request/response models; create response documents `token` and `ingest_url`
- [x] 8.7 Mark the change ✅ in `docs/roadmap.md` when archiving
