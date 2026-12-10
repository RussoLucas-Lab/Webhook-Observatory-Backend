## Why

The frontend will generate its TypeScript types from `/openapi.json`, but the document describes
errors wrongly: every route with parameters advertises FastAPI's `HTTPValidationError`
(`{"detail": [...]}`) for `422`, a body the API never returns, while the real problem+json bodies
(`app/errors.py`) are missing for almost every `401`, `404` and `409`. The few that are declared
(`/health` 503, `/ingest/{token}`) are published under `application/json` instead of
`application/problem+json`. Generated error types would be wrong, so this must be fixed before
building the UI and before `event-delivery-summary` and `delivery-stats` add more routes.

This change is not in `docs/roadmap.md`: it comes from `docs/FRONTEND_READINESS.md` (Change 1). A
task adds it to the roadmap.

## What Changes

- Split the problem body into two OpenAPI-visible models in `app/errors.py`, matching what
  `problem_response()` actually serializes:
  - `ProblemDetail` — `type`, `title`, `status`, `detail`, `instance`, all required in the schema
    (they are always present at runtime).
  - `ValidationProblemDetail(ProblemDetail)` — adds `errors: list[FieldError]` (`FieldError` =
    `loc`, `msg`, unchanged).
- Add shared OpenAPI response helpers (new module `app/openapi.py`) so declarations are not
  repeated per route, and publish both models under `application/problem+json`.
- Declare on every operation the error statuses it can really return:
  - `401` on every `/api/v1` operation (declared once on `api_router`), on `GET /metrics`, and on
    `POST /ingest/{token}` (signature failure).
  - `404` on every operation with a resource id in the path, plus `POST /ingest/{token}`.
  - `409` on `PATCH /endpoints/{endpoint_id}`, `PUT`/`DELETE /endpoints/{endpoint_id}/destinations/{destination_id}`,
    `POST /events/{event_id}/replay`, `POST /deliveries/{delivery_id}/cancel`.
  - `422` with `ValidationProblemDetail` on every operation that has path, query or body input,
    replacing FastAPI's default `HTTPValidationError` declaration, which disappears from
    `components.schemas`.
  - `413` on ingest, `503` on `/health`, `500` on every operation.
- Fix the existing hand-written declarations (`/health`, `/metrics`, ingest, replay, cancel) to use
  the shared helpers and the correct media type.
- Tests: an `app.openapi()` walker (401 on protected operations, 404 on path-id operations, no
  `HTTPValidationError`, every 4xx/5xx under `application/problem+json`), and real `401`, `404`,
  `409`, `422` responses validated against the declared models.
- **No runtime response body changes** in the baseline. Two optional additive changes are left to
  Lucas (see "Decisions for Lucas"): a machine-readable `code` member, and an `errors` array on the
  one `422` that lacks it.

### Non-goals

- No change to error status codes, `detail` texts, headers, or handler logic.
- No custom RFC 9457 `type` URIs.
- `405` and unknown-route `404` are not per-operation and stay documented only in the spec (the
  existing ingest `405` declaration is kept).
- CORS preflight `400 text/plain` (noted in `docs/EXPLORE_RESULT.md` §11) is out of scope.
- No new endpoints, no database changes, no migration.

## Capabilities

### New Capabilities
- (none)

### Modified Capabilities
- `error-responses`: ADDED requirements on how errors are described in the OpenAPI document
  (models, media type, which statuses each kind of operation declares). The existing runtime
  requirements are unchanged. Decision 2 (`errors` on the cross-project
  `422`) is covered by an ADDED requirement in the same delta (additive; `destination-routes`
  requirements stay valid).

## Impact

- Code: `app/errors.py` (models), new `app/openapi.py` (response helpers), `app/api.py`
  (router-level `responses`), every `app/*/router.py`, `app/events/ingest.py`,
  `app/health/router.py`, `app/metrics/router.py`.
- API: `/openapi.json` changes (error schemas only); runtime bodies unchanged. The frontend can
  generate `ProblemDetail` / `ValidationProblemDetail` types.
- Tests: new `tests/unit/test_openapi_errors.py` and `tests/integration/test_error_contract.py`;
  existing OpenAPI assertions in `tests/unit/test_health.py` and
  `tests/integration/test_metrics_api.py` may need updating.
- Docs: `docs/api.md` (error section: point to the schemas), `docs/roadmap.md` (new entry),
  `docs/EXPLORE_RESULT.md` §10–§11 updated at the end of the frontend-readiness work. No ADR needed
  unless decision 1 is accepted (then a short ADR on error codes).

## Decisions for Lucas

1. **Decided: A (no `code` in this change; possible future change).** **Machine-readable error code.** Today bodies have no stable code: `type` is always
   `about:blank` and the frontend can only branch on `status` (and must not parse `detail`).
   Several distinct `404`s (project / endpoint / destination) and `409`s (revoked endpoint,
   disabled destination, delivery not cancellable) are indistinguishable by status alone.
   - A. Keep as is; document statuses only.
   - B. Add an additive `code` member (snake_case, e.g. `project_not_found`,
     `endpoint_revoked`, `destination_disabled`, `delivery_not_cancellable`, `validation_failed`,
     `unauthorized`), always present, declared as an enum in OpenAPI.
   - C. Use RFC 9457 `type` URIs (e.g. `/problems/endpoint-revoked`) instead of `about:blank`.
   - **Recommendation: B**, as a follow-up change (or folded into this one if you prefer).
     It is additive (non-breaking), gives the frontend a typed enum to switch on, and is easier to
     consume than `type` URIs, which RFC 9457 suggests should be dereferenceable documentation we
     don't have. The baseline of this change does not add it.

2. **Decided: B (add `errors` with `loc` `["path","destination_id"]`; `errors` required on every 422).** **Cross-project link `422` has no `errors` array.** `PUT /api/v1/endpoints/{endpoint_id}/destinations/{destination_id}`
   raises `HTTPException(422, "Endpoint and destination belong to different projects.")`, so the
   body has no `errors`, unlike every other `422`.
   - A. Keep it; declare `ValidationProblemDetail.errors` as optional (not required) everywhere.
   - B. Add `errors: [{"loc": ["path", "destination_id"], "msg": "Endpoint and destination belong to different projects."}]`
     (additive), so `errors` is always present on `422` and can be declared required.
   - **Recommendation: B.** Additive, and every `422` gets one shape, so the frontend needs no
     "maybe missing" branch. 

3. **Decided: A (remove the 422 from ingest).** **Phantom `422` on `POST /ingest/{token}`.** `token` is an unconstrained path string, so the
   route never returns `422`, but FastAPI adds a default `422` to any operation with parameters.
   - A. Remove it from the generated document with a small post-processing step in
     `app/openapi.py` (only for operations that opt out).
   - B. Leave a declared-but-unreachable `422` typed as `ValidationProblemDetail`.
   - **Recommendation: A.** The point of the change is that OpenAPI states exactly what the API
     returns; the post-processing is a few lines and is covered by the walker test.

4. **Decided: A (declare 500 everywhere).** **Declare `500` on every operation?** Any route can return the generic `500` problem.
   - A. Declare `500` (`ProblemDetail`) on every operation via the shared helpers.
   - B. Declare nothing for `500`; document it once in `docs/api.md`.
   - **Recommendation: A.** It is real, cheap with shared helpers, and lets the generated client
     type the body of an unexpected failure.
