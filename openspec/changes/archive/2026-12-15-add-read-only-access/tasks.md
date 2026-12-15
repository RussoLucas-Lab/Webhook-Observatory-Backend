## 0. Preconditions

- [x] 0.1 `limit-request-body` is archived; Lucas has answered "Decisions for Lucas"

## 1. Configuration

- [x] 1.1 Add `readonly_api_key` to `Settings` with its validators (D3)
- [x] 1.2 `.env.example`: `READONLY_API_KEY=` (empty) with a one-line warning about what it exposes
- [x] 1.3 Unit tests: absent, empty, too short, equal to the admin key, valid; no value in errors or in `repr`

## 2. Authentication

- [x] 2.1 `Access`, `authenticate`, `require_api_key`, `require_admin` in `app/auth.py` (D1); wire `app/api.py`
- [x] 2.2 Integration test that walks the registered `/api/v1` routes: with the read-only key every non-`GET` is `403`, and no `GET` is `401` or `403`
- [x] 2.3 Tests: `/metrics` → `403`; no side effects after a rejected `POST`, `PATCH`, replay, cancel and revoke; with the setting absent the same key gets the uniform `401`
- [x] 2.4 Existing `401` tests pass unchanged; the read-only key is never logged or echoed

## 3. Access route

- [x] 3.1 `app/access.py` with `GET /access`, included in `api_router` (D4)
- [x] 3.2 Tests for both keys and for no key
- [x] 3.3 Bruno request, so the coverage test passes

## 4. OpenAPI

- [x] 4.1 Declare `403` as in D5
- [x] 4.2 Walker test: `403` is declared exactly on `GET /metrics` and the non-`GET` operations of `/api/v1`

## 5. Quality and docs

- [x] 5.1 Full `pytest`, `ruff check . --fix`, `ruff format .`
- [x] 5.2 ADR-0015 "Optional read-only API key" (context, options, what it exposes, "a GET never writes"), index row, link from ADR-0003
- [x] 5.3 `docs/api.md`, `docs/security.md`, `docs/dev-environment.md`, `docs/roadmap.md`
- [x] 5.4 `openspec validate add-read-only-access --strict` passes; show Lucas the diff summary before archiving
