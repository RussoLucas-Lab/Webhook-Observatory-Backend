## Why

Anyone can exhaust the API's memory without a key. FastAPI reads and parses the whole JSON body of a
route **before** it runs the dependencies, so `require_admin` answers `401` only after the body is in
memory as Python objects. Measured on `main` (one Uvicorn process, `POST /api/v1/projects`, no
`Authorization` header):

| | Response | Peak memory |
|---|---|---|
| Idle | — | 95 MB |
| 30 MB body (`[{},{},…]`) | `401` | **927 MB** |
| Same request, prototype of this change | `413` | 96 MB |

`MAX_INGEST_BODY_BYTES` only protects `POST /ingest/{token}`. On a small container one such request is
enough to get the process killed, so this must be fixed before the API is reachable from the internet.

This change is not in `docs/roadmap.md`: it comes from the review done before the portfolio
deployment. It is the first of three (`limit-request-body`, `add-read-only-access`, `add-demo-mode`)
and is worth having with or without a public demo.

## What Changes

- A pure ASGI middleware limits request bodies to `MAX_REQUEST_BODY_BYTES` (default **64 KiB**) on
  every route except the ingest route, which keeps its own limit. New routes are covered by default.
- A larger body gets `413` problem+json, whether its length is declared or it arrives in chunks. The
  rest of the body is not read into memory.
- The limit applies to bodies a route actually reads. A route without a request body never reads one,
  so it never answers `413` and its contract does not change.
- OpenAPI declares `413` on every operation with a request body.

### Non-goals

- No change to `POST /ingest/{token}` or `MAX_INGEST_BODY_BYTES`.
- No rate limiting (see `add-demo-mode`) and no limit on slow senders.
- The order "body first, then key" stays as it is (decision 2).

## Capabilities

### New Capabilities
- `request-limits`: the size limit for request bodies outside ingest, its error and its
  documentation.

### Modified Capabilities
- `app-configuration`: new setting `MAX_REQUEST_BODY_BYTES` (decision 1). `event-capture` keeps its
  own limit, and `error-responses` already requires every reachable error to be declared.

## Impact

- Code: new `app/body_limit.py`; `app/config.py` (the setting); `app/main.py` (register it); `app/openapi.py` (declare `413`).
- Database: none.
- Configuration: `MAX_REQUEST_BODY_BYTES`, optional, also listed in `.env.example`.
- API: admin requests over the limit (64 KiB by default), accepted until now, get `413`. The only member that could reach
  that size is a project `description`, which has no length limit of its own.
- Tests: `tests/unit/test_body_limit.py`, `tests/integration/test_body_limit.py`, one OpenAPI walker.
- Docs: `docs/dev-environment.md`, `docs/security.md`, `docs/api.md`, `docs/roadmap.md`. No ADR needed.

## Decisions for Lucas

Answered on 2026-12-15.

1. **Constant or setting?** → **Setting** `MAX_REQUEST_BODY_BYTES`, default `65536`. The recommendation
   was a module constant; a setting lets a deployment tune the limit without a code change.
2. **Also check the key before reading the body?** → **Not in this change.** A request without a key and
   with malformed JSON still gets `422`, although `admin-auth` says `401`. With the size limit this is
   harmless, and it is recorded in the roadmap as `authenticate-before-body`.
