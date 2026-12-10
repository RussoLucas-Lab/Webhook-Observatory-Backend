## Context

All errors already go through `app/errors.py`:

- `_http_error` (Starlette `HTTPException`, including router 404/405) →
  `problem_response(request, status, str(exc.detail), headers=exc.headers)`.
- `_validation_error` (`RequestValidationError`) → `422`, `detail` `"The request failed validation."`,
  `errors: [{loc, msg}]` (no `input`/`ctx`/`url`).
- `_unhandled_error` → `500`, `detail` `"An unexpected error occurred."`, plus `X-Request-ID`.

`problem_response` serializes `ProblemDetail(...).model_dump(exclude_none=True)` with media type
`application/problem+json`. So the **actual runtime shapes** are:

```json
// every non-validation error (and the cross-project 422)
{"type": "about:blank", "title": "<HTTP reason phrase>", "status": 404,
 "detail": "Project not found.", "instance": "/api/v1/projects/<uuid>"}

// RequestValidationError (framework or raised by hand)
{"type": "about:blank", "title": "Unprocessable Content", "status": 422,
 "detail": "The request failed validation.", "instance": "/api/v1/projects",
 "errors": [{"loc": ["query", "limit"], "msg": "Input should be less than or equal to 200"}]}
```

`instance` is the path only, and `/ingest/[REDACTED]` for any ingest path. Headers:
`WWW-Authenticate: Bearer` on admin `401` only (ingest signature `401` has none), `Allow` on `405`,
`X-Request-ID` on every response.

Where each error comes from (real code):

| Source | Status | `detail` | `errors` |
|---|---|---|---|
| `app/auth.py:require_admin` | 401 | `Missing or invalid admin API key.` | — |
| `app/events/ingest.py:_bad_signature` | 401 | `Signature verification failed.` | — |
| `ingest.py:_not_found` (unknown/disabled/revoked token, sub-paths) | 404 | `Not Found` | — |
| `ingest.py:_too_large` | 413 | `The request body exceeds the size limit.` | — |
| `ingest.py` `SignatureSecretUnreadable` | 500 | `An unexpected error occurred.` | — |
| `*_not_found` / `_found` in routers | 404 | `Project/Endpoint/Event/Destination/Delivery not found.` | — |
| `endpoints/router.py` `EndpointRevoked` | 409 | `Endpoint is revoked and cannot be changed.` | — |
| `destinations/router.py` `EndpointRevoked` (link/unlink) | 409 | `Endpoint is revoked and its routes cannot be changed.` | — |
| `events/router.py` `DestinationDisabled` | 409 | `Destination is disabled and cannot receive new deliveries.` | — |
| `deliveries/router.py` `NotCancellable` | 409 | `Delivery is <status> and cannot be cancelled.` | — |
| `destinations/router.py` `CrossProjectRoute` | 422 | `Endpoint and destination belong to different projects.` | present after this change (decision 2): `[{loc: ["path","destination_id"], msg}]`; was absent |
| `RequestValidationError` raised by hand: `pagination.py` (cursor), `UrlRejected` (`body.url`), `SameHeader`, `DestinationNotInProject` (`body.destination_id`) | 422 | `The request failed validation.` | present |
| `app/health/router.py` | 503 | `The database is unavailable.` | — |

Current OpenAPI problems: FastAPI adds `422 → HTTPValidationError` to every operation with
parameters; `401/404/409` are declared only on replay, cancel, ingest and metrics; ingest and health
use `"model": ProblemDetail`, which FastAPI publishes under `application/json`; `ProblemDetail`'s
schema has an optional nullable `errors` and an optional `type`, neither of which matches runtime.

### Route / status matrix (what will be declared)

`500` is declared on every operation (decision 4). `401` + `422` on every `/api/v1` operation.

| Operation | 401 | 404 | 409 | 413 | 422 | other |
|---|---|---|---|---|---|---|
| `GET /health` | | | | | | 503 |
| `GET /metrics` | ✓ | | | | | |
| `POST /ingest/{token}` | ✓ (signature) | ✓ | | ✓ | no (decision 3) | 405 (kept) |
| `POST /api/v1/projects` | ✓ | | | | ✓ | |
| `GET /api/v1/projects` | ✓ | | | | ✓ | |
| `GET`, `PATCH /api/v1/projects/{project_id}` | ✓ | ✓ | | | ✓ | |
| `POST`, `GET /api/v1/projects/{project_id}/endpoints` | ✓ | ✓ | | | ✓ | |
| `GET /api/v1/endpoints/{endpoint_id}` | ✓ | ✓ | | | ✓ | |
| `PATCH /api/v1/endpoints/{endpoint_id}` | ✓ | ✓ | ✓ | | ✓ | |
| `POST /api/v1/endpoints/{endpoint_id}/revoke` | ✓ | ✓ | | | ✓ | |
| `GET /api/v1/events` | ✓ | | | | ✓ | |
| `GET /api/v1/events/{event_id}`, `.../body` | ✓ | ✓ | | | ✓ | |
| `POST /api/v1/events/{event_id}/replay` | ✓ | ✓ | ✓ | | ✓ | |
| `POST`, `GET /api/v1/projects/{project_id}/destinations` | ✓ | ✓ | | | ✓ | |
| `GET`, `PATCH /api/v1/destinations/{destination_id}` | ✓ | ✓ | | | ✓ | |
| `GET /api/v1/endpoints/{endpoint_id}/destinations` | ✓ | ✓ | | | ✓ | |
| `PUT`, `DELETE /api/v1/endpoints/{endpoint_id}/destinations/{destination_id}` | ✓ | ✓ | ✓ | | ✓ | |
| `GET /api/v1/deliveries` | ✓ | | | | ✓ | |
| `GET /api/v1/deliveries/{delivery_id}`, `.../attempts` | ✓ | ✓ | | | ✓ | |
| `POST /api/v1/deliveries/{delivery_id}/cancel` | ✓ | ✓ | ✓ | | ✓ | |

Revoke is idempotent today (no 409), and no route has a uniqueness conflict (no unique business
keys), so no other `409` exists. `405` and unknown-route `404` are not per-operation (they are
produced by the router for paths/methods that have no operation) and stay in the `error-responses`
spec only.

## Goals / Non-Goals

**Goals:**
- `/openapi.json` describes exactly the error bodies the API sends, under the right media type.
- Declarations come from a few shared helpers, so a new route gets them by default.
- Model names are stable, because `event-delivery-summary` and `delivery-stats` will reuse them.

**Non-Goals:**
- No runtime change except decision 2: the cross-project `422` gains `errors`. No `code` member (decision 1 = A, deferred).
- No custom problem `type` URIs, no `405` per operation, no CORS preflight changes.

## Decisions

### D1. Models in `app/errors.py`

```python
class FieldError(BaseModel):            # unchanged
    loc: list[str | int]
    msg: str

class ProblemDetail(BaseModel):          # no longer has `errors`
    model_config = ConfigDict(json_schema_serialization_defaults_required=True)
    type: str = "about:blank"
    title: str
    status: int
    detail: str
    instance: str

class ValidationProblemDetail(ProblemDetail):
    errors: list[FieldError]             # required (decision 2 = B)
```

`problem_response()` builds `ValidationProblemDetail` when `errors` is given and `ProblemDetail`
otherwise; `model_dump(exclude_none=True)` then yields the same JSON as today, byte for byte.
`json_schema_serialization_defaults_required` makes `type` required in the published schema,
because it is always sent.

Decision 2 = B: the cross-project `422` now sends `errors` (additive runtime change), so `errors` is
required on every `422`.

*Alternative:* keep one `ProblemDetail` with optional `errors` (today). Rejected: generated types
would say every error may have `errors`, and that it may be `null`.

### D2. Shared response helpers in a new `app/openapi.py`

```python
PROBLEM_MEDIA_TYPE  # re-exported from app.errors

def problem(description: str, *, validation: bool = False) -> dict[str, Any]
    # {"description": ..., "content": {"application/problem+json":
    #     {"schema": {"$ref": "#/components/schemas/ProblemDetail" | ".../ValidationProblemDetail"}}}}

UNAUTHORIZED: dict[int | str, dict[str, Any]]      # {401: problem("Missing or invalid admin API key.")}
VALIDATION_ERROR: dict[int | str, dict[str, Any]]  # {422: problem("The request failed validation.", validation=True)}
INTERNAL_ERROR: dict[int | str, dict[str, Any]]    # {500: problem("An unexpected error occurred.")}
ADMIN_RESPONSES = UNAUTHORIZED | VALIDATION_ERROR | INTERNAL_ERROR

def not_found(*resources: str) -> dict[int | str, dict[str, Any]]   # {404: problem("Project not found. / Endpoint not found.")}
def conflict(description: str) -> dict[int | str, dict[str, Any]]    # {409: problem(description)}
def payload_too_large(description: str) -> ...                      # {413: ...}
def service_unavailable(description: str) -> ...                    # {503: ...}

def install_openapi(app: FastAPI) -> None
```

- `api_router = APIRouter(prefix="/api/v1", dependencies=[Depends(require_admin)], responses=ADMIN_RESPONSES)`:
  FastAPI merges router `responses` into every included operation, and an explicit `422` stops
  FastAPI from adding its default one. Same principle as the auth dependency: a new route cannot
  forget it.
- Each route adds only what is specific: `responses=not_found("Project")`,
  `responses=not_found("Endpoint") | conflict("Endpoint is revoked and cannot be changed.")`, etc.
- `/metrics`: `UNAUTHORIZED | INTERNAL_ERROR` (replaces its hand-written `$ref`). `/health`:
  `service_unavailable(...) | INTERNAL_ERROR`. Ingest: `401`, `404`, `405`, `413`, `500` via the
  helpers (the `200` duplicate declaration stays).

Why hand-written `$ref` instead of `"model": ProblemDetail`: with `model`, FastAPI puts the schema
under the route's own media type (`application/json`, or `text/plain` for `/metrics`), which is
wrong for problem+json. The `$ref` needs the schemas in `components`, hence D3.

### D3. `install_openapi(app)` — one post-processing hook

Called from `create_app()`. Replaces `app.openapi` with a function that calls FastAPI's
`get_openapi(...)` once (cached in `app.openapi_schema`, as FastAPI does) and then:

1. Adds `ProblemDetail`, `ValidationProblemDetail` and `FieldError` to `components.schemas`, from
   `Model.model_json_schema(mode="serialization", ref_template="#/components/schemas/{model}")`
   with nested `$defs` hoisted.
2. Removes the `422` from operations listed in `NO_VALIDATION_ERROR = {("post", "/ingest/{token}")}`
   (decision 3 = A). FastAPI then also never registers `HTTPValidationError` (it adds that schema
   only when it adds a default `422`).

*Alternative:* `openapi_extra` per route. Rejected: it deep-merges and cannot delete a response,
and would not register component schemas.

### D4. Tests

- `tests/unit/test_openapi_errors.py` walks `app.openapi()`:
  - every operation with `security` containing `AdminApiKey` declares `401`;
  - every operation with a path parameter ending in `_id` declares `404`;
  - every `4xx/5xx` has exactly `application/problem+json`, referencing `ProblemDetail`, or
    `ValidationProblemDetail` for `422`;
  - `HTTPValidationError`/`ValidationError` absent; ingest has no `422`; `/health` has no `401`;
  - the five conflict operations declare `409`; every operation declares `500`.
- `tests/integration/test_error_contract.py` triggers real `401` (no key), `404` (unknown project),
  `409` (PATCH a revoked endpoint, plus cancel of a finished delivery), `422` (`limit=0`, bad
  cursor, unsafe destination URL) and validates each body with
  `ProblemDetail.model_validate` / `ValidationProblemDetail.model_validate` using
  `extra="forbid"` copies (so an undeclared member fails), and checks that the body's keys are
  a subset of the `properties` of the schema the operation declares in `app.openapi()` and include
  all of its `required` members. `jsonschema` is not in `uv.lock`, so no full JSON Schema validator
  is added (no new dependency without approval).

## Risks / Trade-offs

- [Router-level `responses` also apply to a future `/api/v1` route that has no input, making its
  `422` unreachable] → today every `/api/v1` operation has a path id or pagination query; the
  walker test documents the rule. Revisit if such a route appears.
- [`get_openapi` internals change in a FastAPI upgrade] → the hook only uses the public
  `get_openapi` and edits the resulting dict; the walker test fails loudly if output changes.
- [Splitting `ProblemDetail` changes its Python import contract (`errors` field removed)] →
  only `app/errors.py` constructs it; `app/health/router.py` and `app/events/ingest.py` import it
  for declarations and move to the helpers. Runtime JSON is unchanged and covered by existing
  error tests (`tests/unit/test_errors.py`).
- [Existing OpenAPI assertions in `tests/unit/test_health.py` and
  `tests/integration/test_metrics_api.py` expect the old declarations] → update them in the same
  task as the route change.

## Migration Plan

No database or runtime change. Deploy is a normal image rebuild; rollback is a revert. The frontend
regenerates its client after the change is merged.

## Open Questions

See "Decisions for Lucas" in `proposal.md` (error `code` member; `errors` on the cross-project
`422`; phantom ingest `422`; `500` everywhere). All decided: 1 = A (no `code`, deferred), 2 = B, 3 = A, 4 = A.
