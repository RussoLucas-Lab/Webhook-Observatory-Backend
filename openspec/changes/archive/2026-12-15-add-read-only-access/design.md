## Context

- `app/auth.py:require_admin` compares one key in constant time and raises one uniform `401`.
- It is used in two places: the parent router of `/api/v1` (`app/api.py`) and `GET /metrics`.
- `tests/integration/test_admin_auth.py` walks the registered routes to prove that all are protected.

## Goals / Non-Goals

**Goals:** a credential that is safe to publish; writes closed by default, including future ones; the
`401` contract unchanged.

**Non-Goals:** roles, stored keys, field-level filtering.

## Decisions

### D1. Two dependencies over one lookup

```python
class Access(StrEnum):
    ADMIN = "admin"
    READ_ONLY = "read_only"

async def authenticate(request, credentials) -> Access:
    """401 unless the credential is one of the configured keys."""
    # Both comparisons always run, so timing does not tell which key was closer.
    is_admin = _matches(candidate, settings.admin_api_key)
    is_reader = _matches(candidate, settings.readonly_api_key)   # False when not configured

async def require_api_key(request, access: Annotated[Access, Depends(authenticate)]) -> None:
    if access is not Access.ADMIN and request.method != "GET":
        raise HTTPException(403, "This API key is read-only.")

async def require_admin(access: Annotated[Access, Depends(authenticate)]) -> None:
    if access is not Access.ADMIN:
        raise HTTPException(403, "This API key is read-only.")
```

`app/api.py` uses `require_api_key`; `/metrics` keeps `require_admin`. The rule stays on the parent
router, so a new route cannot forget it. `HEAD` is not registered by FastAPI for `GET` routes and
keeps answering `405`.

### D2. Order of checks

Key (`401`), then permission (`403`), then field validation (`422`) and existence (`404`). A read-only
client gets the same `403` for a write on an existing and on an unknown id. Two errors still come
earlier, because FastAPI parses the body first: `413` (size) and the `422` for malformed JSON. Neither
reaches the handler.

### D3. Settings

`readonly_api_key: SecretStr | None = None`. An empty string counts as not set, so `.env.example` can
list it empty. At least 32 characters, and different from `ADMIN_API_KEY`: if they were equal, the
published key would be the admin key. The error names `READONLY_API_KEY` and never prints a value.

The key is meant to be public, but it stays a `SecretStr` and is never logged: whether it is published
is the operator's choice, and one rule for every credential is simpler.

### D4. `GET /api/v1/access`

In `app/access.py`, under `api_router`. Reads the result of `authenticate` (FastAPI caches the
dependency within the request) and returns a Pydantic model with a closed enum. No database access.

### D5. OpenAPI

`403` is declared on `GET /metrics` and on every `/api/v1` operation whose method is not `GET`,
derived in `install_openapi`. The `401` description becomes "Missing or invalid API key."; the
`detail` of the response does not change, because existing specs and clients rely on it.

## Transactions and failure behavior

Authentication does not touch the database. A `403` is raised before the handler runs, so nothing is
written or locked.

## Risks / Trade-offs

- [Someone enables it on an instance with real data] → off by default; stated in ADR-0015, in
  `docs/security.md` and next to the variable in `.env.example`.
- [A future `GET` with side effects would be open to readers] → ADR-0015 states the rule: a `GET` never
  writes.
- [Reads can still be hammered] → rate limiting comes with `add-demo-mode`. Do not publish the key
  before that.

## Prototype results

On a throwaway copy with the read-only key: `GET /api/v1/projects` and `/stats/overview` → `200`;
`POST` and `PATCH /api/v1/projects` → `403`; `GET /metrics` → `403`.
