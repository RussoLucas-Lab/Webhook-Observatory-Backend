## 0. Preconditions

- [x] 0.1 Lucas has answered "Decisions for Lucas"; update spec and design first if an answer differs from the recommendation

## 1. Reproduce

- [x] 1.1 `tests/unit/test_body_limit.py`: a route with a JSON body and a declared length over the limit must answer `413`. Run it and see it fail

## 2. Middleware

- [x] 2.0 Add `max_request_body_bytes` to `app/config.py` and `.env.example`; default and invalid-value tests in `tests/unit/test_config.py` (D5)
- [x] 2.1 Create `app/body_limit.py` with `BodyLimitMiddleware` (D1)
- [x] 2.2 Register it in `create_app` inside `CORSMiddleware` (D2); test 1.1 passes
- [x] 2.3 Unit tests: chunked body over the limit; exactly the limit; one byte over; a lying `Content-Length` (smaller than the body) is still counted; a route without a body ignores an oversized one

## 3. OpenAPI

- [x] 3.1 Declare `413` on every operation with a `requestBody` in `app/openapi.py` (D4)
- [x] 3.2 Walker in `tests/unit/test_openapi_errors.py`: operations with a `requestBody` declare `413`, the others do not

## 4. Integration

- [x] 4.1 `tests/integration/test_body_limit.py`: oversized `POST /api/v1/projects` without a key → `413`, nothing stored; small one without a key → still `401`
- [x] 4.2 The `413` has `X-Request-ID`, and CORS headers for an allowed origin
- [x] 4.3 Ingest accepts a body over 64 KiB and up to `MAX_INGEST_BODY_BYTES`

## 5. Quality and docs

- [x] 5.1 Full `pytest`, `ruff check . --fix`, `ruff format .`
- [x] 5.2 Repeat the measurement of the proposal against the container (30 MB, no key) and note the memory in the PR
- [x] 5.3 `docs/security.md` (inbound payload handling) and `docs/api.md` (`413`), `docs/dev-environment.md` (`MAX_REQUEST_BODY_BYTES`)
- [x] 5.4 `docs/roadmap.md`: add this change, and `authenticate-before-body` under possible future changes
- [x] 5.5 `openspec validate limit-request-body --strict` passes; show Lucas the diff summary before archiving
