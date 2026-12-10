## 0. Before coding

- [x] 0.1 Record Lucas's answers to the four "Decisions for Lucas" in `proposal.md` (1=A, 2=B, 3=A, 4=A); update design/spec/tasks and re-run `openspec validate document-error-responses --strict`

## 1. Error models (`app/errors.py`)

- [x] 1.1 Remove `errors` from `ProblemDetail`, add `json_schema_serialization_defaults_required=True`, add `ValidationProblemDetail(ProblemDetail)` with `errors` (required, decision 2 = B)
- [x] 1.2 Make `problem_response()` build `ValidationProblemDetail` when `errors` is given; existing `tests/unit/test_errors.py` stays green (runtime JSON unchanged)

## 2. Shared OpenAPI helpers (`app/openapi.py`)

- [x] 2.1 Add `problem()`, `UNAUTHORIZED`, `VALIDATION_ERROR`, `INTERNAL_ERROR`, `ADMIN_RESPONSES`, `not_found()`, `conflict()`, `payload_too_large()`, `service_unavailable()`
- [x] 2.2 Add `install_openapi(app)`: register `ProblemDetail`, `ValidationProblemDetail`, `FieldError` in `components.schemas` (hoisting `$defs`), drop `422` for operations in `NO_VALIDATION_ERROR` (decision 3), cache the result; call it from `create_app()`

## 3. Declarations on routes

- [x] 3.1 `app/api.py`: pass `responses=ADMIN_RESPONSES` to `api_router`
- [x] 3.2 `app/projects/router.py`: `404` on get/update
- [x] 3.3 `app/endpoints/router.py`: `404` on every operation (project or endpoint), `409` on `update_endpoint`
- [x] 3.4 `app/destinations/router.py`: cross-project link `422` raises `RequestValidationError` with `errors` `loc` `["path","destination_id"]` (decision 2); `404` on every operation (project, endpoint, destination as applicable), `409` on `link_destination` and `unlink_destination`
- [x] 3.5 `app/events/router.py`: `404` on get/body/replay, `409` on replay; replace the hand-written replay `responses`
- [x] 3.6 `app/deliveries/router.py`: `404` on get/attempts/cancel, `409` on cancel; replace the hand-written cancel `responses`
- [x] 3.7 `app/events/ingest.py`: `401`, `404`, `405`, `413`, `500` via helpers (keep the `200` duplicate entry); no `422`
- [x] 3.8 `app/health/router.py` (`503`, `500`) and `app/metrics/router.py` (`401`, `500`) via helpers; update the OpenAPI assertions in `tests/unit/test_health.py` and `tests/integration/test_metrics_api.py`

## 4. Tests

- [x] 4.1 `tests/unit/test_openapi_errors.py`: walker — every operation with `AdminApiKey` security declares `401`; every operation with a `*_id` path parameter declares `404` (scenarios "Protected operations declare 401", "Operations with a path id declare 404")
- [x] 4.2 Same file: every `4xx/5xx` is only `application/problem+json` referencing `ProblemDetail` / `ValidationProblemDetail` for `422`; `/health` 503 is problem+json; every operation declares `500`
- [x] 4.3 Same file: `ProblemDetail`, `ValidationProblemDetail`, `FieldError` in components with the required members; no `HTTPValidationError`/`ValidationError`; every `/api/v1` operation declares `422`; the five conflict operations declare `409`; ingest declares `401/404/405/413/500` and no `422`; `/health` has no `401`
- [x] 4.4 `tests/integration/test_error_contract.py`: real `401` (no key) validates against `ProblemDetail`, has `WWW-Authenticate: Bearer` and the declared keys only
- [x] 4.5 Real `404` (unknown project) validates against `ProblemDetail`, `instance` equals the path
- [x] 4.6 Real `409` (PATCH revoked endpoint; cancel a finished delivery) validates against `ProblemDetail`
- [x] 4.7 Real `422` (`limit=0`, invalid cursor not echoed, unsafe destination URL with `loc` `["body","url"]`, cross-project link, which now has `errors`) validates against `ValidationProblemDetail`
- [x] 4.8 Real ingest signature `401` validates against `ProblemDetail`, has no `WWW-Authenticate`, `instance` is `/ingest/[REDACTED]`
- [x] 4.9 Run the full suite: `docker compose run --rm api pytest`

## 5. Quality and docs

- [x] 5.1 `docker compose run --rm api ruff check . --fix` and `ruff format .` clean
- [x] 5.2 (verified via `/openapi.json` schema tests and real-body conformance tests; visual `/docs` check left to Lucas) Check `/docs` by hand: error responses show `application/problem+json` with the right schema
- [x] 5.3 `docs/api.md`: error section names `ProblemDetail` / `ValidationProblemDetail` and the shared declarations
- [x] 5.4 `docs/roadmap.md`: add `document-error-responses` (from `docs/FRONTEND_READINESS.md`) with its status
- [x] 5.5 `openspec validate document-error-responses --strict` passes; show Lucas the diff summary before archiving
