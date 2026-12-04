## Context

After `bootstrap-project` the API exposes only `/health`; there are no tables besides
`alembic_version`. ADR-0003 already decided the admin model: one static admin API key, sent as
`Authorization: Bearer`, guarding `/api/v1`. `docs/api.md` fixes the list contract
(`?limit&cursor`, `{items, next_cursor}`, newest first, max 200) and `docs/data-model.md` fixes the
`projects` columns. This change turns those docs into code and sets patterns (auth dependency,
feature module layout, pagination helper, partial updates) that every later admin resource reuses.

Existing building blocks: `app/config.py` (`Settings`, `ConfigError`, `hide_input_in_errors=True`),
`app/errors.py` (`problem_response`, handlers for `HTTPException` incl. `headers=`, and for
`RequestValidationError` without input echo), `app/db.py` (`Base` with naming convention,
`get_session`, sessionmaker with `expire_on_commit=False`), `create_app(settings)` factory, tests
with truncate-based isolation against a real PostgreSQL.

## Goals / Non-Goals

**Goals:**
- Make it structurally impossible to add an unprotected `/api/v1` route by accident.
- One uniform, non-leaking `401` for every credential failure.
- Projects CRUD-minus-delete with correct PATCH semantics (absent vs `null`).
- A small, reusable keyset pagination helper that is stable under equal timestamps.

**Non-Goals:**
- DELETE, users/workspaces, multiple keys or rotation, rate limiting, audit log.
- Unique project names; secondary indexes on `projects`.
- A generic query builder / repository layer.

## Decisions

### 1. `ADMIN_API_KEY` in `Settings`
`admin_api_key: SecretStr` (required) plus a `field_validator` that rejects values shorter than 32
characters (`len(value.get_secret_value()) < 32`). `SecretStr` hides it in `repr`, and the existing
`hide_input_in_errors=True` + `ConfigError` formatting names the variable but never the value.

- Because the API and the worker share one `Settings` class, the worker will also require the key.
  Accepted: both read the same `.env`/Compose environment, and splitting settings classes now is
  more code than value. (Alternative: `admin_api_key: SecretStr | None` validated only in
  `create_app` — rejected, it moves validation away from config and weakens "fail at startup".)
- `.env.example` already has a 33-char placeholder, so "Example file loads" keeps passing.
- `tests/conftest.py` sets a default `ADMIN_API_KEY` env var (like it does for `DATABASE_URL`) so
  every `Settings(...)` built in tests is valid; CI env gets one too.

### 2. Router-level dependency, not middleware
`app/api.py` defines `api_router = APIRouter(prefix="/api/v1", dependencies=[Depends(require_admin)])`
and includes feature routers (`projects`). `create_app` includes `api_router`; `/health` stays on
its own router.

Why a dependency on the router: any route added to a feature router included under `api_router`
is protected by construction, and FastAPI propagates the dependency's security scheme into OpenAPI
for every operation. Middleware would need its own path matching (`startswith("/api/v1")`), would
bypass FastAPI's exception handlers/OpenAPI, and is easier to get subtly wrong (e.g. path
normalisation). A test enumerates `app.routes` under `/api/v1` and asserts each returns `401`
without a header, so a future route mounted elsewhere by mistake is caught.

### 3. `require_admin` with `HTTPBearer(auto_error=False)`
`app/auth.py`:

```python
bearer = HTTPBearer(auto_error=False, scheme_name="AdminApiKey")

async def require_admin(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> None:
    expected = request.app.state.settings.admin_api_key.get_secret_value()
    if credentials is None or not hmac.compare_digest(
        credentials.credentials.encode("utf-8"), expected.encode("utf-8")
    ):
        raise HTTPException(401, "Missing or invalid admin API key.",
                            headers={"WWW-Authenticate": "Bearer"})
```

- `HTTPBearer` gives the OpenAPI `http/bearer` scheme for free and already matches the scheme
  case-insensitively; with `auto_error=False` it returns `None` for missing header, other scheme or
  empty credential, so all failure modes funnel into one `raise` → one identical response, rendered
  by the existing `HTTPException` handler (problem+json, header preserved).
- **Bytes comparison**: `hmac.compare_digest(str, str)` raises `TypeError` for non-ASCII strings.
  Starlette decodes headers as latin-1, so a header like `Bearer ñ` would produce a `500`.
  Encoding both sides as UTF-8 makes any input comparable and keeps the check constant-time.
  (Length difference still leaks via timing; acceptable for a 32+ char random key.)
- The settings come from `request.app.state.settings`, so tests using `create_app(settings)` work.
- Nothing in this path logs the header or the key; the detail string is static.

### 4. Projects module
`app/projects/{models,schemas,service,router}.py`.

**Model / migration** (autogenerated, reviewed by hand):

```sql
CREATE TABLE projects (
    id          uuid PRIMARY KEY,                      -- pk_projects; generated in Python (uuid4)
    name        varchar(120) NOT NULL,
    description text NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now()
);
```

No other index: listing scans a tiny table. `id` default is client-side `uuid.uuid4` (UUIDv7 via
Python 3.14 stdlib is a possible future change). Both timestamps default to `now()` (transaction
start time), so on insert `created_at == updated_at` exactly. No ORM `onupdate`: `updated_at` is
set explicitly by the service only when something changed, so no accidental bumps.
`migrations/env.py` must import `app.projects.models` so autogenerate sees the table.

**Schemas** (Pydantic v2, `extra="forbid"` on input models so typos are `422`, not silently ignored):
- `ProjectCreate`: `name: str = Field(min_length=1, max_length=120)`, `description: str | None = None`.
- `ProjectUpdate`: `name: str | None = Field(None, min_length=1, max_length=120)`,
  `description: str | None = None`, plus a `field_validator("name")` that rejects `None`. Field
  validators do not run on defaults, so this fires only when `name` is explicitly sent as `null`.
- `ProjectRead`: `id, name, description, created_at, updated_at` (`from_attributes=True`).

Leading/trailing whitespace is stored as sent (no trimming), a deliberate simplification.

**Service** (all in one short transaction per request; no outbound I/O):
- `create`: add, `commit`, `refresh` (loads server-generated timestamps; needed because lazy loads
  are not allowed in async sessions).
- `get`: `session.get(Project, id)` → `None` → router raises `HTTPException(404, "Project not found.")`.
- `update(project_id, data)`: load; for each field in `data.model_fields_set`, compare and assign if
  different; if anything changed set `updated_at = func.now()`; `commit`; `refresh`. `{}` or
  identical values → no UPDATE statement, `updated_at` untouched.
  Concurrent PATCHes are last-write-wins per field; no row lock, since there is no invariant across
  fields to protect.

**Router**: thin; path param typed as `uuid.UUID` so malformed ids are `422` by FastAPI
validation; `POST` declares `status_code=201`; every route has explicit `response_model`.

### 5. Pagination helper (`app/pagination.py`)
Keyset (seek) pagination on `(created_at DESC, id DESC)`:

```sql
SELECT ... FROM projects
WHERE (created_at, id) < (:cursor_created_at, :cursor_id)   -- omitted on the first page
ORDER BY created_at DESC, id DESC
LIMIT :limit + 1;
```

- Fetch `limit + 1`; if the extra row exists, drop it and build `next_cursor` from the last
  returned row; otherwise `next_cursor = null`.
- **Why the `id` tie-breaker is mandatory**: `now()` is the transaction start time, so rows
  inserted in one transaction share `created_at`. Ordering/seeking on `created_at` alone would skip
  or duplicate rows at a page boundary. The row comparison makes the order total, and Postgres'
  uuid ordering (bytewise) matches the `ORDER BY`, so the seek condition is exact.
- **Why keyset and not OFFSET**: stable under inserts (new rows land before page 1, not shifting
  later pages) and O(page) instead of O(offset).
- **Cursor format**: base64url (no padding) of compact JSON `{"t": "<created_at ISO 8601, µs>",
  "i": "<uuid>"}`. Opaque to clients, unsigned: it is only usable with the admin key, and
  tampering can only make the admin see a different slice of data they can already see.
  Postgres `timestamptz` has microsecond precision and the ISO format keeps all 6 digits, so
  round-trips are exact.
- **Public pieces** (kept small, no generic repository):
  - `Cursor` (dataclass: `created_at: datetime`, `id: UUID`), `encode_cursor(Cursor) -> str`,
    `decode_cursor(str) -> Cursor` (raises `ValueError` on any malformed input).
  - `PageParams` dependency: `limit: Annotated[int, Query(ge=1, le=200)] = 50`,
    `cursor: str | None = None`; decoding failure raises `RequestValidationError` with
    `loc=("query", "cursor")` and a fixed message, so the existing handler returns `422` without
    echoing the value.
  - `Page[T]` generic Pydantic model: `items: list[T]`, `next_cursor: str | None`.
  - `paginate(stmt, created_col, id_col, params) -> Select` adds `WHERE`/`ORDER BY`/`LIMIT` and
    `build_page(rows, params, to_item) -> Page[T]` slices and builds the cursor. Events and
    deliveries will reuse these with their own sort column.

### 6. ADR
The cursor/keyset strategy is a cross-cutting convention that later resources must follow; it is
captured as a task to write `docs/decisions/0007-keyset-cursor-pagination.md` (this design is the
source text).

## Risks / Trade-offs

- [Worker now requires `ADMIN_API_KEY` although it does not use it] → shared `.env`, documented in
  `.env.example`; revisit if settings are ever split per process.
- [Existing local `.env` files without the key break startup] → clear `ConfigError` naming the
  variable; `.env.example` already contains it; README/roadmap note.
- [Unsigned cursor can be crafted] → only affects what an already-authorised admin sees; malformed
  content → `422`.
- [Timing side channel on key length] → negligible with a ≥32-char random key; values compared in
  constant time otherwise.
- [No index for listing] → fine for a handful of projects; possible future change adds
  `(created_at DESC, id DESC)` index when data grows (events will need it from day one).
- [Equal-timestamp test depends on inserting in one transaction] → the test inserts rows through a
  single session/transaction directly, which reproduces the real cause.

## Migration Plan

1. Add `ADMIN_API_KEY` to local `.env` (≥32 chars) and to CI env.
2. `docker compose run --rm api alembic upgrade head` creates `projects`.
3. Rollback: `alembic downgrade -1` drops `projects`; revert the code.

## Open Questions

- None blocking. Possible future changes: UUIDv7 ids (Python 3.14), listing index on `projects`.
