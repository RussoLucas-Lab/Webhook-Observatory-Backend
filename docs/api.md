# API

FastAPI generates the OpenAPI document at `/openapi.json` and Swagger UI at `/docs`.
This file lists the intended surface; the exact behavior is defined in `openspec/specs/`.

## Authentication

| Route group | Credential |
|---|---|
| `/api/v1/**` | `Authorization: Bearer <ADMIN_API_KEY>` (compared with `hmac.compare_digest`) |
| `/ingest/{token}` | The token in the path. Never accepts the admin key. |
| `/health` | None |

Missing/invalid admin key → `401` problem+json with `WWW-Authenticate: Bearer`. The response is the
same whether the header is missing, uses another scheme or carries a wrong key. The `Bearer` scheme
name is case-insensitive.

## Public ingest

| Method | Path | Result |
|---|---|---|
| POST | `/ingest/{token}` | `202` stored · `200` duplicate · `401` bad signature · `404` unknown/disabled/revoked · `413` too large |

```json
{ "event_id": "3f6c…", "status": "accepted", "received_at": "2026-01-15T12:30:00Z" }
```

Any content type is accepted; the body is stored as raw bytes.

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
| PATCH | `/endpoints/{endpoint_id}` | name, status (`active`/`disabled`) |
| POST | `/endpoints/{endpoint_id}/revoke` | `200` + endpoint; final |

Representation: `id`, `project_id`, `name`, `token_prefix`, `status`
(`active`/`disabled`/`revoked`), `created_at`, `updated_at`, `revoked_at` (set only when revoked).

Create accepts only `name` (1–120 characters, not unique). The response adds `token` and
`ingest_url` (`<PUBLIC_BASE_URL>/ingest/<token>`) and carries `Cache-Control: no-store`. A lost token
cannot be recovered: revoke the endpoint and create another.

`PATCH` changes only the members present; `null`, unknown members and `status: revoked` are `422`.
`updated_at` changes only when a stored value actually changes.

Revoking works from `active` and `disabled` and cannot be undone. Revoking again returns `200` with
the endpoint unchanged. Any `PATCH` on a revoked endpoint, including `{}`, is `409`.

Unknown project or endpoint → `404`; malformed id → `422`.

Signature secret/header (and `has_signature_secret`), `event_id_header` and `max_body_bytes` arrive
with `verify-signatures`, `deduplicate-events` and `capture-events`.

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

### Events

| Method | Path | Notes |
|---|---|---|
| GET | `/events` | filters: `endpoint_id`, `project_id`, `from`, `to`, `external_event_id`, `limit`, `cursor` |
| GET | `/events/{event_id}` | metadata + body + its deliveries |
| GET | `/events/{event_id}/body` | raw bytes with original `Content-Type` |
| POST | `/events/{event_id}/replay` | body: `{ "destination_id": "…" }` → `201` new delivery |

Event detail returns `body` as text when it decodes as UTF-8, otherwise `body_base64`.

### Deliveries

| Method | Path | Notes |
|---|---|---|
| GET | `/deliveries` | filters: `event_id`, `destination_id`, `status`, `limit`, `cursor` |
| GET | `/deliveries/{delivery_id}` | |
| GET | `/deliveries/{delivery_id}/attempts` | ordered by `attempt_number` |
| POST | `/deliveries/{delivery_id}/cancel` | only `pending` / `retry_scheduled`; else `409` |

## Conventions

- JSON with snake_case fields; UUID ids; ISO 8601 UTC timestamps.
- `POST` creates (`201` + resource), `PATCH` partially updates, no `PUT` for resources except links.
- Errors: RFC 9457 `application/problem+json`:

```json
{
  "type": "about:blank",
  "title": "Conflict",
  "status": 409,
  "detail": "Delivery is already succeeded and cannot be cancelled.",
  "instance": "/api/v1/deliveries/3f6c…/cancel"
}
```

  Validation errors add `"errors": [{ "loc": [...], "msg": "..." }]`.
- Pagination: `?limit=50&cursor=<opaque>`; response `{ "items": [...], "next_cursor": "…" | null }`.
  The cursor encodes the last `(sort_timestamp, id)` (ADR-0007). `limit` is 1–200, default 50.
  A `limit` out of range or not an integer, or a cursor that cannot be decoded, is `422` with
  `errors[].loc` pointing at the query parameter.
- Lists are ordered newest first.
- Breaking changes go to `/api/v2` (not expected for this project).
- Secrets are write-only: accepted on create/update, never returned.
