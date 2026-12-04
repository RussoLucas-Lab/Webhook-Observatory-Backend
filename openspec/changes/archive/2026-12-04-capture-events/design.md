## Context

`add-ingest-endpoints` gave every endpoint a token stored as `sha256(token)` and an `ingest_url`,
but no route answers on that URL. This change adds the public ingest route and the admin read API
for what it stores. It is the first route that:

- is **public** (outside `/api/v1`, no admin key): anything on the internet can hit it;
- reads a body of **untrusted size**, possibly slowly;
- carries a **secret in the path**, which Uvicorn's access log and our problem+json `instance` would
  otherwise print.

Existing pieces it reuses: `app/endpoints/tokens.py::hash_token`, `app/pagination.py` (keyset
cursor, ADR-0007), `app/errors.py` (problem+json), the revoke/patch row lock in
`app/endpoints/service.py` (`SELECT … FOR UPDATE`), and the per-request `AsyncSession` from
`app/db.py::get_session`. Raw-body storage is already decided (ADR-0004).

## Goals / Non-Goals

**Goals:**
- Store accepted requests byte-exact, with redacted headers/query, and answer `202` only after commit.
- Never hold a DB connection while waiting on the network (reading the body).
- Make revocation final for ingest too: once revoke returns, no event is accepted.
- Keep the token out of every response body and log line.
- Let the operator list, filter and inspect events, and download the raw body safely.

**Non-Goals:**
- Deliveries (`deliver-events`), HMAC (`verify-signatures`), dedup / `external_event_id`
  (`deduplicate-events`), per-endpoint `max_body_bytes`, rate limiting, structured logs, metrics,
  retention. See the proposal for the full list.

## Decisions

### D1. Module layout

```text
app/events/
├── models.py      # Event
├── schemas.py     # IngestAccepted, EventSummary, EventDetail, EventFilters
├── redaction.py   # pure functions: filter_headers, filter_query (unit-tested)
├── ingest.py      # public router: POST /ingest/{token} + body reading
├── service.py     # ingest transaction, list/get queries
└── router.py      # admin router: GET /events, /events/{id}, /events/{id}/body
app/logging_filters.py   # access-log redaction filter
```

`ingest.py` is a separate router because it is mounted at the app root **without** the admin
dependency, while `router.py` is included in `api_router` (and so inherits auth). Keeping them in
different files makes "a public route by accident" visible in review.

### D2. Ingest flow and transaction boundaries

```text
1. TX-A  lookup     SELECT id, status FROM ingest_endpoints WHERE token_hash = :h
                    → end the transaction (rollback; connection back to the pool)
                    → not found / not active → 404
2. no TX read body  Content-Length > limit → 413
                    stream chunks, count bytes, > limit → 413
3. TX-B  store      SELECT status FROM ingest_endpoints WHERE id = :id FOR SHARE
                    → not active → rollback → 404
                    INSERT INTO events (...) VALUES (...) RETURNING id, received_at
                    COMMIT
4.       respond    202 {event_id, status: "accepted", received_at}
```

**Why two transactions with the body read in between.** Reading the body waits on the sender's
network. A sender that trickles 1 MiB over a minute (a "slowloris") would keep a pooled DB
connection checked out for that whole minute if a transaction were open; a few dozen such senders
exhaust the pool (SQLAlchemy's default is 5 + 10 overflow) and the whole API stops answering. This is
the inbound version of the project rule "never hold a DB transaction open during an outbound HTTP
call". `AsyncSession` keeps the connection from the first query until the transaction ends, so the
service ends TX-A explicitly with `await session.rollback()` (it only read) before touching the body.

**Why look up the token before reading the body.** An unknown token is rejected without reading up
to 1 MiB, and it gives the spec'd order: bad token → `404` even when the body is too large.

**Why re-check the status in TX-B with `FOR SHARE`.** Between TX-A and TX-B the endpoint can be
disabled or revoked. Revoke and PATCH lock the row with `FOR UPDATE`; `FOR SHARE` conflicts with
`FOR UPDATE`, so the two are serialised:

- revoke commits first → TX-B waits, then sees `revoked` → `404`, nothing stored;
- TX-B locks first → revoke waits until the event is committed → the event was accepted *before*
  the revocation, which is the correct history.

The `INSERT`'s foreign key check alone is not enough: it takes `FOR KEY SHARE`, and even when that
waits for the revoke's lock, afterwards it only verifies that the row still exists, not its
`status`. (And a plain `UPDATE` of a non-key column takes `FOR NO KEY UPDATE`, which `FOR KEY SHARE`
does not wait for at all.) Alternatives considered: a single
`INSERT … SELECT … WHERE status = 'active'` (works too, but without a lock it can still interleave
with a revoke under READ COMMITTED and is harder to explain and test); doing everything in one
transaction (rejected: slowloris, above).

`received_at` is `now()` of TX-B (the commit-side time), which is also what the `202` returns.

### D3. Reading the body with a limit

The ingest route declares **no body parameter**, so FastAPI never calls `await request.body()`
(which would read without limit). Instead:

```python
declared = request.headers.get("content-length")
if declared is not None and int(declared) > limit:       # h11 already rejects non-numeric values
    raise PayloadTooLarge
body = bytearray()
async for chunk in request.stream():
    body += chunk
    if len(body) > limit:
        raise PayloadTooLarge
```

The `Content-Length` check is the cheap early exit; the counter is the real guarantee, because the
header can be absent (chunked) or the client may keep sending. `limit` is
`settings.max_ingest_body_bytes`. `413` is raised as an `HTTPException`, so it goes through the
single problem+json handler.

### D4. Header and query filtering (`redaction.py`)

Pure functions over what Starlette gives us, so they can be unit-tested without HTTP:

- `filter_headers(request.headers.raw)` — the raw list keeps duplicates and order. Names are
  lower-cased; hop-by-hop names dropped; duplicates joined with `", "`; sensitive → `"[REDACTED]"`.
- `filter_query(request.query_params.multi_items())` → `dict[str, list[str]]`; names keep their
  case (query names are case-sensitive), sensitivity compares `name.lower().replace("_", "-")`.
- `is_sensitive(name)`: exact set `{authorization, proxy-authorization, cookie, set-cookie,
  x-api-key}` or substring in `{token, secret, password, passwd, api-key, apikey, session}`, after
  the same normalisation. `_` → `-` makes `access_token`, `api_key`, `X_API_KEY` match.
- NUL (`\x00`) in query names/values is replaced with U+FFFD: PostgreSQL `jsonb` rejects `\u0000`
  and the insert would fail with a `500`. Header values cannot contain NUL (h11 rejects them).

The `signature_header` truncation from `docs/security.md` is added by `verify-signatures`, which
owns that column.

### D5. Table and migration `0004`

```sql
CREATE TABLE events (
    id            uuid PRIMARY KEY,
    endpoint_id   uuid NOT NULL REFERENCES ingest_endpoints (id),
    method        varchar(10) NOT NULL,
    content_type  text,                       -- NULL when the header was absent
    raw_body      bytea NOT NULL,
    body_size     integer NOT NULL,
    headers       jsonb NOT NULL,
    query_params  jsonb NOT NULL,
    source_ip     inet,
    received_at   timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ck_events_body_size_matches CHECK (body_size = octet_length(raw_body))
);
CREATE INDEX ix_events_endpoint_id_received_at_id ON events (endpoint_id, received_at DESC, id DESC);
CREATE INDEX ix_events_received_at_id            ON events (received_at DESC, id DESC);
```

- `content_type` is `text`, not `varchar(255)` as in `data-model.md`: truncating it would break
  `GET /events/{id}/body`, and the header size is already bounded by the HTTP server.
- No `ON DELETE` on `endpoint_id`: endpoints are never hard-deleted (revoke instead). Retention will
  delete events, not endpoints.
- `project_id` is **not** stored; it is read through a join on `ingest_endpoints` (an endpoint never
  changes project, but one source of truth is simpler than a denormalised copy).
- The CHECK makes `body_size` impossible to get wrong.
- `external_event_id` and its partial unique index come with `deduplicate-events`.
- No enum types, so `downgrade()` is just `DROP TABLE events` (with its indexes).

### D6. Admin queries

List (only summary columns — never `raw_body`/`headers`, so large TOASTed values are not read):

```sql
SELECT e.id, e.endpoint_id, ie.project_id, e.method, e.content_type, e.body_size,
       e.source_ip, e.received_at
FROM events e JOIN ingest_endpoints ie ON ie.id = e.endpoint_id
WHERE (:endpoint_id IS NULL OR e.endpoint_id = :endpoint_id)       -- added only when given
  AND (:project_id  IS NULL OR ie.project_id = :project_id)
  AND (:from IS NULL OR e.received_at >= :from)
  AND (:to   IS NULL OR e.received_at <  :to)
  AND (e.received_at, e.id) < (:cursor_t, :cursor_id)               -- when a cursor is given
ORDER BY e.received_at DESC, e.id DESC
LIMIT :limit + 1;
```

Built with SQLAlchemy and `paginate(statement, Event.received_at, Event.id, params)`; the cursor
helper is generic over the timestamp column. A cursor is not bound to the filters: it only means
"strictly after this `(received_at, id)`", so it stays correct whatever filters accompany it.

`from`/`to` are `AwareDatetime | None` query parameters (`from` via `Query(alias="from")`, since it
is a Python keyword). Pydantic rejects naive timestamps → `422` with `loc` `["query", "from"]`.
Unknown `endpoint_id`/`project_id` are just filters that match nothing → `200` empty.

Detail: one `SELECT` of the event with the join; `body` = `raw_body.decode("utf-8")` (strict), on
`UnicodeDecodeError` `body_base64` = `base64.b64encode(raw_body)`.

### D7. Raw body response

```python
Response(content=raw_body, headers={
    "content-type": content_type or "application/octet-stream",
    "x-content-type-options": "nosniff",
    "content-disposition": f'attachment; filename="{event_id}.bin"',
    "content-security-policy": "sandbox",
})
```

The content type is passed as a header, not as `media_type=`: Starlette appends `; charset=utf-8` to
`text/*` media types, which would change the stored value. The value is safe as a header because it
arrived as one. The three defensive headers matter because the bytes are attacker-controlled: a
`text/html` body opened by the frontend (or a browser) must not run scripts in the API's origin.

### D8. Keeping the token out of responses and logs

- **problem+json `instance`**: `problem_response` maps any path starting with `/ingest/` to
  `/ingest/[REDACTED]`. This covers `404`, `405` (raised by the router before our code), `413`,
  `422` and `500`.
- **Uvicorn access log**: a `logging.Filter` attached to the `uvicorn.access` logger rewrites the
  path argument of the record (`args[2]` in Uvicorn's `'%s - "%s %s HTTP/%s" %d'` format) to
  `/ingest/[REDACTED]` when it starts with `/ingest/`, dropping the query string. Installed once in
  `create_app()` (Uvicorn configures logging before importing the app and keeps existing loggers, so
  the filter survives, also with `--reload`). A unit test pins the record format, so an Uvicorn
  upgrade that changes it fails loudly. Alternatives: `--no-access-log` (loses useful logs for every
  route), our own access-log middleware (duplicates Uvicorn's).
- **WebSocket upgrades** (found during implementation): with WebSocket support enabled, Uvicorn logs
  an upgrade request as `"WebSocket <path>" 403` on `uvicorn.error`, which the access-log filter does
  not see, so the token would be printed. The app has no WebSockets, so the `Dockerfile` and
  `compose.yaml` commands add `--ws none`; an upgrade is then an ordinary `GET` (`405`, redacted).
- **Malformed ingest URLs** (found during implementation): `//ingest/<token>` matches no route but
  was echoed and logged, so "ingest path" means any number of leading slashes (`app/ingest_paths.py`,
  shared by `instance` masking and the log filter). `/ingest/<token>/` made Starlette answer `307`
  with the token in `Location`; a hidden route on `/ingest/{token}/{rest:path}` answers `404` instead.
  Disabling `redirect_slashes` for the whole app was rejected: it changes every admin route.
- **Our own code** logs no ingest lines in this change (structured `ingest.*` events arrive with
  `add-structured-logging`); `_unhandled_error` already logs the route template, not the path.

### D9. Source IP and proxy headers

`source_ip` = `request.client.host`, validated with `ipaddress.ip_address` (anything else, e.g.
Starlette's `TestClient` value `"testclient"`, becomes `NULL` instead of an `inet` error).

Uvicorn enables `--proxy-headers` **by default**, trusting `X-Forwarded-For` from
`FORWARDED_ALLOW_IPS` (default `127.0.0.1`). A request made from inside the container to
`localhost` could then spoof `source_ip`. The `Dockerfile` and `compose.yaml` commands add
`--no-proxy-headers`, so `request.client` is always the TCP peer. Running behind a real reverse proxy
(with an explicit trusted list) is a possible future change.

### D10. Public route in OpenAPI

The ingest operation declares `status_code=202`, `response_model=IngestAccepted`, `responses` for
`404`/`405`/`413` with the `ProblemDetail` model, and an `openapi_extra` `requestBody` of
`*/*` binary, so Swagger UI can send a body even though the handler reads the raw stream. It is
tagged `ingest`, separately from the admin tags.

### D11. Settings

`max_ingest_body_bytes: int = Field(default=1_048_576, gt=0)` in `app/config.py`. `1MB` fails integer
parsing, `0`/`-1` fail `gt=0`; the existing `ConfigError` wrapper names the variable.

## Risks / Trade-offs

- [Each in-flight ingest buffers up to `MAX_INGEST_BODY_BYTES` in memory] → bounded per request;
  many concurrent large requests are a rate-limiting problem (possible future change).
- [A slow sender still occupies an event-loop task] → no DB connection is held; Uvicorn's
  `--timeout-keep-alive` and h11 limits apply. Acceptable for this project.
- [Early `413` without reading the body] → some clients see a connection reset instead of the `413`
  when they keep uploading. Common, accepted behaviour; tests use clients that read the response.
- [`FOR SHARE` makes ingest wait for a concurrent PATCH/revoke on the same endpoint] → those
  transactions are a single-row update; the wait is milliseconds.
- [`received_at` is the store time, not the first byte's arrival time] → the difference is the body
  upload time; documented, fine for inspection.
- [Access-log filter depends on Uvicorn's record layout] → pinned by a unit test (D8).
- [Event list without filters scans by `received_at`] → dedicated index; validate with
  `EXPLAIN ANALYZE` once there is data.
- [Unknown filter ids return an empty list] → a typo in an id looks like "no events"; consistent with
  filters being filters, and avoids an extra lookup.

## Migration Plan

1. `alembic upgrade head` applies `0004` (new table and indexes only; no data migration).
2. Deploy the new image (Dockerfile/compose command gains `--no-proxy-headers --ws none`).
3. Rollback: `alembic downgrade -1` drops `events` (stored events are lost — acceptable in this
   project), then redeploy the previous image.

## Open Questions

Resolved on 2026-12-04: the developer approved every recommended answer (A), which the specs
already follow.

1. **Per-endpoint `max_body_bytes`.** (A, recommended) one global `MAX_INGEST_BODY_BYTES` now; per-
   endpoint override is a future change. (B) add the column and expose it in endpoint create/patch
   (also modifies the `ingest-endpoints` spec and its representation).
2. **Proxy headers.** (A, recommended) run Uvicorn with `--no-proxy-headers`; `source_ip` is always
   the TCP peer. (B) keep Uvicorn's default (trusts `X-Forwarded-For` from `127.0.0.1`).
3. **Access log.** (A, recommended) filter that rewrites ingest paths. (B) disable the access log.
4. **Unknown `endpoint_id`/`project_id` filter.** (A, recommended) `200` with no items. (B) `404`.
