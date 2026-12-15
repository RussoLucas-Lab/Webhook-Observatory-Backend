# API

FastAPI generates the OpenAPI document at `/openapi.json` and Swagger UI at `/docs`.
This file lists the intended surface; the exact behavior is defined in `openspec/specs/`.

## Authentication

| Route group | Credential |
|---|---|
| `/api/v1/**` | `Authorization: Bearer <ADMIN_API_KEY>`, or `<READONLY_API_KEY>` for `GET` only (compared with `hmac.compare_digest`) |
| `/ingest/{token}` | The token in the path. Never accepts the admin key. |
| `/health` | None |
| `/metrics` | `Authorization: Bearer <ADMIN_API_KEY>` only, the same `401` as `/api/v1` |

Missing/invalid key → `401` problem+json with `WWW-Authenticate: Bearer`. The response is the
same whether the header is missing, uses another scheme or carries a wrong key (only
[`X-Request-ID`](#request-id) differs, as on any two responses). The `Bearer` scheme name is
case-insensitive.

### Read-only key

Optional (`READONLY_API_KEY`, ADR-0015). It can send any `GET` under `/api/v1`. Every other method,
and `GET /metrics`, answer `403` problem+json (`This API key is read-only.`) before the handler runs,
whether or not the resource exists. `413` and the `422` for malformed JSON can still come first,
because the body is parsed before authentication.

`GET /api/v1/access` returns `{"access": "admin"}` or `{"access": "read_only"}`, so a client can
disable write actions without trying them. It does not end a session on `403`: only `401` means the
key is not valid.

## Request id

Every response of every route, errors included, has one `X-Request-ID` header, and the log records of
that request carry the same value as `request_id`.

- A request may send its own `X-Request-ID`: one header of 1–64 characters of `A-Z a-z 0-9 . _ -`
  is reused. Anything else is ignored and a UUID is generated; the request is never rejected for it.
- It is not in any response body, not stored, and not sent to destinations. A webhook sender's
  `X-Request-Id` is still stored with the event's headers.
- With CORS enabled, browsers may send it and read it (`Access-Control-Expose-Headers`). Exception:
  the `500` of an unhandled error has no CORS headers at all, so a browser cannot read that response
  or its id (the header is there for other clients). Fixing this is a possible future change.

## Request body limit

Outside `/ingest/{token}`, a route that reads a request body answers `413` problem+json when the body
is over `MAX_REQUEST_BODY_BYTES` (default 64 KiB), with or without a valid admin key. Exactly the
limit is accepted, and routes without a body never answer `413`. The server may close the connection
while the client is still uploading, so some clients report a reset connection instead of reading
the `413`.

## Public ingest

| Method | Path | Result |
|---|---|---|
| POST | `/ingest/{token}` | `202` stored · `200` duplicate · `401` missing/invalid signature · `404` unknown/disabled/revoked · `405` other method · `413` too large |

```json
{ "event_id": "3f6c…", "status": "accepted", "received_at": "2026-01-15T12:30:00Z" }
```

Any content type is accepted; the body is stored as raw bytes. `202` is sent only after the commit,
and every `202` creates a new event.

On an endpoint with an `event_id_header`, a request that repeats the id of a stored event of that
endpoint creates nothing (no event, no delivery) and is answered `200` with that event:

```json
{ "event_id": "3f6c…", "status": "duplicate", "received_at": "2026-01-15T12:30:00Z" }
```

The rules are in [reliability.md](reliability.md#ingest-idempotency-deduplication). Without the
setting, two identical requests are two events.

- Only `POST`. Any other method is `405`, whether or not the token is valid.
- A trailing slash, extra path segments or a doubled leading slash are `404`, never a redirect.
- Errors are problem+json with `instance` always `/ingest/[REDACTED]`, never the token. Unknown,
  disabled and revoked tokens get byte-identical `404` bodies.
- `413` when the body is over `MAX_INGEST_BODY_BYTES` (default 1 MiB): from `Content-Length` before
  reading, and by counting bytes for chunked requests. Exactly the limit is accepted. A bad token is
  `404` even if the body is too large.
- Disabling or revoking also applies to requests still being received: they get `404`.
- `401` only on endpoints with a signature secret: the signature header is missing, repeated,
  malformed or wrong. The response is the same for every reason and has no `WWW-Authenticate`.
- The checks run in a fixed order: token (`404`), size (`413`), signature (`401`), duplicate (`200`).
- The signature is `hex(HMAC_SHA256(secret, raw_body))` in the endpoint's `signature_header`,
  optionally prefixed with `sha256=` (see [security.md](security.md#hmac-signature-verification-optional-per-endpoint)).
- A changed secret or header also applies to requests still being received.
- `500` if the stored secret cannot be decrypted: nothing is stored.

## Metrics

`GET /metrics` → `200`, Prometheus text format (`text/plain; version=0.0.4`), admin key required.
Outside `/api/v1` because Prometheus looks there by default; the protection is declared on the
route. It lists the ingest counters and histogram, and the two queue gauges computed from the
database at that moment. The worker has its own target on `WORKER_METRICS_PORT`, with no
authentication and published on `127.0.0.1` only. Metrics, labels and limits:
[observability.md](observability.md#metrics).

## Admin API (`/api/v1`)

### Projects

| Method | Path | Notes |
|---|---|---|
| POST | `/projects` | `201` |
| GET | `/projects` | paginated |
| GET | `/projects/{project_id}` | |
| PATCH | `/projects/{project_id}` | name, description |

`name` is 1–120 characters and not unique; `description` is optional. Unknown body fields → `422`.
Unknown id → `404`; malformed id → `422`.

`PATCH` changes only the members present in the body: an absent member is left as is,
`"description": null` clears it, and `"name": null` is `422`. `updated_at` changes only when a
stored value actually changes.

### Ingest endpoints

| Method | Path | Notes |
|---|---|---|
| POST | `/projects/{project_id}/endpoints` | `201`; response includes `token` and `ingest_url` **once** |
| GET | `/projects/{project_id}/endpoints` | paginated; every status, revoked included |
| GET | `/endpoints/{endpoint_id}` | shows `token_prefix`, never the token or its hash |
| PATCH | `/endpoints/{endpoint_id}` | name, status (`active`/`disabled`), signature secret and header, event id header |
| POST | `/endpoints/{endpoint_id}/revoke` | `200` + endpoint; final |

Representation: `id`, `project_id`, `name`, `token_prefix`, `status`
(`active`/`disabled`/`revoked`), `signature_header`, `has_signature_secret`, `event_id_header`
(`null` = no deduplication), `created_at`, `updated_at`, `revoked_at` (set only when revoked).

Create requires `name` (1–120 characters, not unique). Optional: `signature_secret` (1–255
characters without control characters; turns verification on) and `signature_header` (an HTTP token
of up to 100 characters, default `X-Signature`). The secret is write-only: stored encrypted, never
returned, not even masked. The response adds `token` and
`ingest_url` (`<PUBLIC_BASE_URL>/ingest/<token>`) and carries `Cache-Control: no-store`. A lost token
cannot be recovered: revoke the endpoint and create another.

Also optional: `event_id_header`, the header carrying the provider's event id (an HTTP token of up
to 100 characters, or `null`). `422` if it is a name whose value is stored redacted (see
[security.md](security.md#inbound-payload-handling)) or equals `signature_header`, ignoring case.

`PATCH` changes only the members present. `event_id_header` sets or replaces the name, `null` clears
it and absent keeps it; the "differs from `signature_header`" rule applies to the resulting values.
A `signature_secret` string replaces the secret,
`"signature_secret": null` removes it and absent keeps it; changing the header keeps the secret.
`null` for any other member, unknown members and `status: revoked` are `422`. `updated_at` changes
only when a stored value actually changes (setting a secret always counts).

Revoking works from `active` and `disabled` and cannot be undone. Revoking again returns `200` with
the endpoint unchanged. Any `PATCH` on a revoked endpoint, including `{}`, is `409`.

Unknown project or endpoint → `404`; malformed id → `422`.

A per-endpoint `max_body_bytes` is a possible
future change.

### Destinations and routes

| Method | Path | Notes |
|---|---|---|
| POST | `/projects/{project_id}/destinations` | URL validated |
| GET | `/projects/{project_id}/destinations` | |
| GET | `/destinations/{destination_id}` | `has_auth_header`, never the value |
| PATCH | `/destinations/{destination_id}` | |
| PUT | `/endpoints/{endpoint_id}/destinations/{destination_id}` | link (idempotent, `204`) |
| DELETE | `/endpoints/{endpoint_id}/destinations/{destination_id}` | unlink (`204`) |
| GET | `/endpoints/{endpoint_id}/destinations` | linked destinations |

Representation: `id`, `project_id`, `name`, `url`, `status` (`active`/`disabled`), `timeout_ms`,
`max_attempts`, `auth_header_name` (or `null`), `has_auth_header`, `created_at`, `updated_at`.
Lists are paginated and include every status. There is no delete: disable instead.

Create requires `name` (1–120 characters, not unique) and `url`. Optional: `timeout_ms`
(1000–30000, default 10000), `max_attempts` (1–10, default 5) and `auth_header`:

```json
{ "name": "Billing", "url": "https://hooks.example.com/billing",
  "auth_header": { "name": "Authorization", "value": "Bearer …" } }
```

The value is write-only: stored encrypted, never returned, not even masked. `name` is an HTTP token
of up to 100 characters and cannot be a header the system sets (`Host`, `Content-Length`,
`Content-Type`, `Transfer-Encoding`, `Connection`, `User-Agent`, `Idempotency-Key`,
`X-Webhook-Observatory-*`). `value` is 1–4096 characters without control characters.

`PATCH` changes only the members present. An `auth_header` object replaces name and value together;
`"auth_header": null` removes it; absent keeps it. `null` for any other member, unknown members and
other statuses are `422`. `updated_at` changes only when a stored value changes (setting an auth
header always counts).

A `url` that is unsafe (see [security.md](security.md#outbound-requests-ssrf-prevention)) is `422`
with `errors[].loc` `["body", "url"]`, on create and on every update that includes `url`. The message
never repeats the URL or the resolved addresses.

Routes: `PUT` and `DELETE` take no body, answer `204` and are idempotent. A revoked endpoint's routes
are frozen (`409`); listing them still works. Linking across projects is `422` (unlinking such a pair
is a `204` no-op). Disabled endpoints and destinations can be linked. Unlinking never changes
events. The linked list is ordered by link time, most recent first.

Unknown project, endpoint or destination → `404`; malformed id → `422`.

### Events

| Method | Path | Notes |
|---|---|---|
| GET | `/events` | filters: `endpoint_id`, `project_id`, `external_event_id`, `from`, `to`, `delivery_status`, `limit`, `cursor` |
| GET | `/events/{event_id}` | metadata + headers + query + body |
| GET | `/events/{event_id}/body` | raw bytes with original `Content-Type` |
| POST | `/events/{event_id}/replay` | body: `{ "destination_id": "…" }` → `201` + the new delivery; `404`, `409`, `422` below |

List items are metadata only: `id`, `endpoint_id`, `project_id`, `method`, `content_type`
(or `null`), `body_size`, `source_ip` (or `null`), `received_at`, `delivery_summary`.

`delivery_summary` counts every delivery of the event, replays included:

```json
{ "total": 2,
  "by_status": { "pending": 0, "processing": 0, "retry_scheduled": 0,
                 "succeeded": 1, "dead_letter": 1, "cancelled": 0 },
  "overall_status": "failed" }
```

`overall_status` is the first rule that matches:

| Condition | `overall_status` |
|---|---|
| no deliveries | `no_deliveries` |
| any `dead_letter` | `failed` |
| any `pending`, `processing` or `retry_scheduled` | `in_progress` |
| any `succeeded` | `succeeded` |
| otherwise (all `cancelled`) | `cancelled` |

A dead-lettered event stays `failed` after a successful replay: `by_status.succeeded` shows the
recovery.

The `delivery_status` filter takes one of those five values (anything else → `422`) and combines
with the other filters and the cursor. It reflects the state at the time of each request, so an
event can enter or leave the filtered list while you page through it.

Filters are combined with AND. `from` is inclusive and `to` exclusive; both are ISO 8601 with a UTC
offset (naive or malformed → `422`). In a query string write the offset as `Z` or encode `+` as
`%2B`. An unknown `endpoint_id` or `project_id` gives an empty list, not `404`. Events of disabled
and revoked endpoints are listed.

Detail adds `headers`, `query_params` (name → list of values), `body`, `body_base64` and
`deliveries`: `body` is text when the bytes are valid UTF-8, otherwise `body_base64` is set.
`deliveries` lists every delivery of the event (delivery representation below), oldest first, or
`[]` when the event had no linked active destination.

`/body` returns the exact bytes with the stored `Content-Type` (`application/octet-stream` if there
was none) plus `X-Content-Type-Options: nosniff`, `Content-Disposition: attachment` and
`Content-Security-Policy: sandbox`.

**Replay** creates one new delivery of the stored event to one destination per request. The
destination must be an `active` destination of the event's project; it does not have to be linked to
the endpoint. Every request creates a delivery: the route is not idempotent. The body takes only
`destination_id`. Unknown event → `404`; unknown or other-project destination, invalid body or
malformed id → `422` (for the destination, `errors[].loc` is `["body", "destination_id"]`);
disabled destination → `409`.

Events carry `external_event_id` (the provider's id, or `null`). The list filter
`external_event_id` (1–255 characters) is an exact, case-sensitive match.

### Deliveries

| Method | Path | Notes |
|---|---|---|
| GET | `/deliveries` | filters: `event_id`, `destination_id`, `status`, `limit`, `cursor` |
| GET | `/deliveries/{delivery_id}` | |
| GET | `/deliveries/{delivery_id}/attempts` | `{ "items": [...] }` ordered by `attempt_number`; not paginated |
| POST | `/deliveries/{delivery_id}/cancel` | `200` + delivery; only `pending` / `retry_scheduled` (already `cancelled` → `200`, unchanged); else `409` |

The filters combine with AND. A filter id that matches nothing gives an empty page; a malformed
UUID or a `status` that is not one of the six delivery statuses is `422` with `errors[].loc` equal
to `["query", "<name>"]`. Newest first by `created_at`, then `id`.

A delivery has `id`, `event_id`, `destination_id`, `status`, `attempt_count`, `max_attempts`
(snapshot of the destination's value when the delivery was created), `next_attempt_at`,
`lease_expires_at`, `last_error_code`, `dead_letter_reason`, `is_replay`, `created_at`,
`updated_at`, `completed_at`.

An attempt has `id`, `delivery_id`, `attempt_number`, `outcome`, `http_status`, `error_code`,
`error_message` (fixed text, never the URL), `response_excerpt` (first 2 KB of the destination's
answer), `started_at`, `finished_at`, `duration_ms`. Neither representation exposes the destination
URL, its auth header or the request headers. The attempt list is not paginated: a delivery has at
most `max_attempts` (10) attempts.

### Statistics

| Method | Path | Notes |
|---|---|---|
| GET | `/stats/overview` | totals of a window |
| GET | `/stats/timeseries` | the same events and deliveries per UTC bucket; `bucket` = `hour` (default) or `day` |

Both are read-only and answered by one SQL statement. For dashboards; `/metrics` stays the target
for Prometheus (in-process counters since start, no time window or filters).

**Parameters** (all optional): `from`, `to` (ISO 8601 with a UTC offset), `endpoint_id`,
`destination_id`. The window is `[from, to)`; by default the last 24 hours (`to` = now, `from` =
`to` − 24 h). The response echoes it in UTC. Limits: at most 366 days and 744 buckets (31 days of
hours). Violations are `422` with `errors[].loc` naming the parameter (`to` for an empty or inverted
window, `from` for one too long, `bucket` for too many buckets).

**Anchors**: events count by `received_at`, deliveries by `created_at`, attempts by `started_at`.
Deliveries are grouped by their status *at request time*, so a recent window keeps changing until
its deliveries finish. Replays are deliveries of their own.

**Filters** combine with AND; an unknown id gives zeros, not `404`. `endpoint_id` selects by the
event's endpoint. `destination_id` selects deliveries and attempts by the delivery's destination,
and events that have at least one delivery to it.

Overview body (`success_rate` is `succeeded / (succeeded + dead_letter)`, `null` without any;
`retries` are attempts with `attempt_number` > 1; latency covers attempts that sent a request):

```json
{"from": "2026-01-14T12:00:00Z", "to": "2026-01-15T12:00:00Z",
 "events_received": 3,
 "deliveries": {"total": 6, "success_rate": 0.75,
   "by_status": {"pending": 0, "processing": 0, "retry_scheduled": 1,
                 "succeeded": 3, "dead_letter": 1, "cancelled": 1}},
 "attempts": {"total": 9, "retries": 3,
   "latency_ms": {"avg": 182.4, "p95": 610.0, "sample_count": 8}}}
```

Timeseries body: one item for every bucket that overlaps the window, zero-filled, oldest first. A
partial first or last bucket counts only rows inside the window, so buckets add up to the overview.

```json
{"from": "2026-01-15T10:00:00Z", "to": "2026-01-15T11:00:00Z", "bucket": "hour",
 "buckets": [{"start": "2026-01-15T10:00:00Z", "events_received": 2,
   "deliveries": {"total": 1,
     "by_status": {"pending": 0, "processing": 0, "retry_scheduled": 0,
                   "succeeded": 1, "dead_letter": 0, "cancelled": 0}}}]}
```

Only stored rows are counted: what retention deleted (`RETENTION_DAYS`) is gone from the numbers,
and windows reaching further back are accepted.

## Conventions

- JSON with snake_case fields; UUID ids; ISO 8601 UTC timestamps.
- `POST` creates (`201` + resource), `PATCH` partially updates, no `PUT` for resources except links.
- Errors: RFC 9457 `application/problem+json`:

```json
{
  "type": "about:blank",
  "title": "Conflict",
  "status": 409,
  "detail": "Delivery is succeeded and cannot be cancelled.",
  "instance": "/api/v1/deliveries/3f6c…/cancel"
}
```

  Validation errors (`422`) add `"errors": [{ "loc": [...], "msg": "..." }]`, always present, also
  for an endpoint and a destination of different projects (`loc` `["path", "destination_id"]`).
  `/openapi.json` publishes `ProblemDetail` (all five members required) and
  `ValidationProblemDetail` (adds `errors`) under `application/problem+json`, and every operation
  declares the error statuses it can return (`401`, `403`, `404`, `409`, `422`, `500`, plus the ingest and
  health specifics). Shared declarations live in `app/openapi.py`. There is no machine-readable
  `code`: branch on `status`.
- Pagination: `?limit=50&cursor=<opaque>`; response `{ "items": [...], "next_cursor": "…" | null }`.
  The cursor encodes the last `(sort_timestamp, id)` (ADR-0007). `limit` is 1–200, default 50.
  A `limit` out of range or not an integer, or a cursor that cannot be decoded, is `422` with
  `errors[].loc` pointing at the query parameter.
- Lists are ordered newest first.
- Breaking changes go to `/api/v2` (not expected for this project).
- Secrets are write-only: accepted on create/update, never returned.
