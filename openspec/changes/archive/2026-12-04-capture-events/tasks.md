## 1. Kick-off

- [x] 1.1 Confirm the Open Questions in `design.md` with the developer (per-endpoint `max_body_bytes`, proxy headers, access-log filter, unknown filter ids); update proposal/specs/design if any answer differs from the recommendation
- [x] 1.2 Mark `capture-events` as 🟨 (in progress) in `docs/roadmap.md`

## 2. Configuration: `MAX_INGEST_BODY_BYTES`

- [x] 2.1 Add `max_ingest_body_bytes: int = Field(default=1_048_576, gt=0)` to `Settings` in `app/config.py`
- [x] 2.2 Unit tests in `tests/unit/test_config.py`: default in "Defaults applied"; `0`, `-1`, `1MB` fail naming `MAX_INGEST_BODY_BYTES`; `.env.example` still loads

## 3. Redaction helpers

- [x] 3.1 Create `app/events/__init__.py` and `app/events/redaction.py` with `is_sensitive`, `filter_headers`, `filter_query` (design D4)
- [x] 3.2 Unit tests `tests/unit/test_redaction.py`: exact sensitive names, substring rules, `_` read as `-` (`access_token`, `API_KEY`), hop-by-hop dropped, repeated header joined with `, `, ordinary headers kept verbatim, query lists keep order and name case, NUL → U+FFFD, empty query → `{}`

## 4. Model and migration

- [x] 4.1 Create `app/events/models.py`: `Event` with the columns, FK, CHECK and both indexes of design D5; import it in `migrations/env.py`
- [x] 4.2 Generate migration `0004` (`alembic revision --autogenerate -m "create events"`), rename to `2026_12_04_0004_create_events.py` with revision `0004` / `down_revision = "0003"`, review by hand: `inet`, `jsonb`, `bytea`, CHECK, both DESC indexes, `downgrade` drops the table
- [x] 4.3 Apply with `alembic upgrade head`, then verify the `downgrade -1` / `upgrade head` round-trip

## 5. Token hygiene (before the public route exists)

- [x] 5.1 In `app/errors.py`, make `problem_response` report `instance` `/ingest/[REDACTED]` for any path starting with `/ingest/`; unit test in `tests/unit/test_errors.py`
- [x] 5.2 Create `app/logging_filters.py` with the `uvicorn.access` filter (design D8) and install it once in `create_app()`
- [x] 5.3 Unit test `tests/unit/test_logging_filters.py`: a record built in Uvicorn's access-log format (`'%s - "%s %s HTTP/%s" %d'`) with `/ingest/<token>?api_key=x` is rewritten to `/ingest/[REDACTED]`; admin paths are left untouched; installing twice adds one filter
- [x] 5.4 Add `--no-proxy-headers` to the Uvicorn command in `Dockerfile` and `compose.yaml` (design D9)

## 6. Ingest route

- [x] 6.1 Create `app/events/schemas.py` with `IngestAccepted` (`event_id`, `status: Literal["accepted"]`, `received_at`)
- [x] 6.2 Create `app/events/service.py::lookup_active_endpoint` (TX-A, ends the transaction with `rollback`) and `store_event` (TX-B: `SELECT status … FOR SHARE`, insert, commit; returns `None` if no longer active) as in design D2
- [x] 6.3 Create `app/events/ingest.py`: `POST /ingest/{token}` without body parameter; hash token → lookup → bounded body read (design D3) → redaction → `store_event` → `202`; `404`/`413` via `HTTPException`; `source_ip` validated with `ipaddress`; OpenAPI metadata of design D10
- [x] 6.4 Mount the ingest router in `app/main.py` (root, no admin dependency); confirm the "every admin route is protected" test still passes and does not cover `/ingest`

## 7. Ingest integration tests (`tests/integration/test_ingest.py`)

- [x] 7.1 Accept: JSON webhook `202` with exact keys, event readable with `method`/`content_type`/`body_size` `28`; same request twice → two events; no `Authorization` needed
- [x] 7.2 Byte-exact: form body, unusual-spacing JSON, binary `00 FF FE 80 0A`, empty body with no content type (`body_size` `0`, `content_type` `null`)
- [x] 7.3 `404`: unknown token, disabled (then re-enabled → `202`), revoked, admin key as token; nothing stored; byte-identical bodies across disabled/revoked/unknown
- [x] 7.4 `405`: `GET` and `PUT` on a valid ingest URL → problem+json, nothing stored
- [x] 7.5 `413`: declared length over limit, chunked body over limit (async generator content, no `Content-Length`), exactly the limit → `202`, oversize to unknown token → `404` (set `MAX_INGEST_BODY_BYTES=1024` via settings override)
- [x] 7.6 Headers: sensitive headers redacted and their values absent from the detail response, ordinary headers kept, hop-by-hop dropped, repeated header joined
- [x] 7.7 Query: lists stored, sensitive names redacted, `%00` → U+FFFD, no query → `{}`
- [x] 7.8 Source IP: peer address recorded (set the ASGI client address in the test transport), `X-Forwarded-For` stored as a header but not used
- [x] 7.9 Race: forced interleaving — hold `FOR UPDATE` on the endpoint in a second session, start ingest, assert it blocks in TX-B, revoke and commit → ingest `404`, no event; plus "revoked while the body is being received" (revoke between lookup and the end of a streamed body) and "ingest after revoke returned → `404`"
- [x] 7.10 Token hygiene: `404` and `413` bodies don't contain the token and `instance` is `/ingest/[REDACTED]`; `202` body/headers don't contain it; with `caplog` at `DEBUG` no record contains the token, `q-secret` or the unknown token

## 8. Admin event routes

- [x] 8.1 Add `EventSummary`, `EventDetail` and the list filter parameters (`endpoint_id`, `project_id`, `from`/`to` as `AwareDatetime` with `alias="from"`) to `app/events/schemas.py`
- [x] 8.2 Add `list_page` (summary columns + join, filters, `paginate` on `received_at`) and `get_detail` to `app/events/service.py` (design D6)
- [x] 8.3 Create `app/events/router.py`: `GET /events`, `GET /events/{event_id}` (UTF-8 → `body`, else `body_base64`), `GET /events/{event_id}/body` (design D7); include it in `api_router`

## 9. Admin integration tests (`tests/integration/test_events.py`)

- [x] 9.1 Representation: list item exact keys and UTC `received_at`
- [x] 9.2 List: newest first; filter by endpoint; by project (join); time window (`from` inclusive, `to` exclusive — insert events with fixed `received_at`); filters + walking pages 2/2/1; unknown endpoint → empty `200`; events of revoked endpoints listed
- [x] 9.3 List errors: malformed `endpoint_id`, `from=yesterday`, naive `to` → `422` with matching `loc`; `limit=201` → `422`
- [x] 9.4 Detail: text body with `café`, binary → `body_base64` `AP/+gAo=`, empty body → `""`; unknown `404`; malformed `422` at `event_id`
- [x] 9.5 Body download: exact bytes and `Content-Type: text/plain` unchanged (no charset added), no content type → `application/octet-stream`, HTML body gets `nosniff` / `attachment` / `sandbox`; unknown `404`
- [x] 9.6 Auth: unauthenticated list `401` without event data; wrong key on body download `401` without payload

## 10. Docs and quality gates

- [x] 10.1 Update `docs/api.md`: ingest (only `POST`, `405`, error bodies, `instance` masking, `413` rules) and events (filters and their semantics, list item shape, detail body/base64, body download headers, `deliveries` member arrives with `deliver-events`, `external_event_id` filter with `deduplicate-events`)
- [x] 10.2 Update `docs/data-model.md` (`events`): `content_type` as `text`, CHECK on `body_size`, storage shape of `headers` / `query_params`, `(received_at DESC, id DESC)` index, `external_event_id` added by `deduplicate-events`; `ingest_endpoints.max_body_bytes` marked as a possible future change
- [x] 10.3 Update `docs/security.md`: `_` read as `-` in name matching, NUL replacement, body download headers, access-log redaction, `--no-proxy-headers`
- [x] 10.4 Run `ruff check . --fix` and `ruff format .`; both clean
- [x] 10.5 Run the full `pytest` suite against the test database; all green
- [x] 10.6 Manual demo: `docker compose up -d --build`, create project + endpoint, `curl` a webhook to `ingest_url`, inspect it via `/api/v1/events`; check `docker compose logs api` shows `/ingest/[REDACTED]` and `/docs` shows the ingest operation with a request body
- [x] 10.7 Mark the change ✅ in `docs/roadmap.md` when archiving
