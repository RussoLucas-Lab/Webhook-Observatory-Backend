# Data model

PostgreSQL 17, SQLAlchemy 2.x typed models, Alembic migrations. All IDs are UUID, all timestamps
`TIMESTAMPTZ` in UTC. Names below are the target; the migrations are the real source.

```mermaid
erDiagram
    PROJECTS ||--o{ INGEST_ENDPOINTS : owns
    PROJECTS ||--o{ DESTINATIONS : owns
    INGEST_ENDPOINTS ||--o{ ENDPOINT_DESTINATIONS : routes
    DESTINATIONS ||--o{ ENDPOINT_DESTINATIONS : routes
    INGEST_ENDPOINTS ||--o{ EVENTS : receives
    EVENTS ||--o{ DELIVERIES : creates
    DESTINATIONS ||--o{ DELIVERIES : targets
    DELIVERIES ||--o{ DELIVERY_ATTEMPTS : records
```

## Tables

### `projects`

| Column | Type | Notes |
|---|---|---|
| id | uuid PK | |
| name | varchar(120) | not null |
| description | text | nullable |
| created_at, updated_at | timestamptz | |

### `ingest_endpoints`

| Column | Type | Notes |
|---|---|---|
| id | uuid PK | |
| project_id | uuid FK → projects | |
| name | varchar(120) | |
| token_hash | char(64) | SHA-256 hex of the token, **unique** |
| token_prefix | varchar(8) | first chars of the token, to recognize it in lists |
| status | enum `endpoint_status` | `active` / `disabled` / `revoked` |
| signature_secret_encrypted | bytea | Fernet; null = no HMAC verification |
| signature_header | varchar(100) | not null, default `X-Signature` |
| event_id_header | varchar(100) | nullable; header carrying the provider event id (dedup); null = no deduplication |
| max_body_bytes | integer | not created: per-endpoint limit is a possible future change (the global `MAX_INGEST_BODY_BYTES` applies) |
| created_at, updated_at | timestamptz | |
| revoked_at | timestamptz | nullable |

CHECK `(status = 'revoked') = (revoked_at IS NOT NULL)`.

### `destinations`

| Column | Type | Notes |
|---|---|---|
| id | uuid PK | |
| project_id | uuid FK → projects | |
| name | varchar(120) | |
| url | text | validated (see security.md) |
| status | enum `destination_status` | `active` / `disabled` |
| timeout_ms | integer | 1000–30000, default 10000 |
| max_attempts | smallint | 1–10, default 5 |
| auth_header_name | varchar(100) | nullable, e.g. `Authorization` |
| auth_header_value_encrypted | bytea | Fernet, nullable, never returned |
| created_at, updated_at | timestamptz | |

CHECK constraints: `timeout_ms` and `max_attempts` ranges, and name/value of the auth header both set
or both `NULL`. Index `(project_id, created_at DESC, id DESC)` for the project listing.

### `endpoint_destinations`

| Column | Type | Notes |
|---|---|---|
| endpoint_id | uuid FK | PK part |
| destination_id | uuid FK | PK part |
| created_at | timestamptz | |

Both must belong to the same project (checked in the service; `project_id` is immutable on both
rows, so the check cannot be raced). Indexes: `(endpoint_id, created_at DESC, destination_id DESC)`
for listing, and `(destination_id)`.

### `events`

| Column | Type | Notes |
|---|---|---|
| id | uuid PK | |
| endpoint_id | uuid FK → ingest_endpoints | |
| external_event_id | varchar(255) | nullable, from `event_id_header`; CHECK `<> ''` |
| method | varchar(10) | |
| content_type | text | nullable; never truncated, the body download sends it back |
| raw_body | bytea | exact bytes received (ADR-0004) |
| body_size | integer | CHECK `body_size = octet_length(raw_body)` |
| headers | jsonb | filtered + redacted: `{"name": "value"}`, lower-cased, repeats joined with `, ` |
| query_params | jsonb | filtered + redacted: `{"name": ["value", …]}` |
| source_ip | inet | nullable |
| received_at | timestamptz | default now() |

### `deliveries`

| Column | Type | Notes |
|---|---|---|
| id | uuid PK | also the `Idempotency-Key` sent to the destination |
| event_id | uuid FK → events | |
| destination_id | uuid FK → destinations | |
| status | enum `delivery_status` | `pending`, `processing`, `retry_scheduled`, `succeeded`, `dead_letter`, `cancelled` |
| attempt_count | smallint | default 0; incremented on claim |
| max_attempts | smallint | snapshot of the destination value |
| next_attempt_at | timestamptz | when it becomes claimable |
| lease_expires_at | timestamptz | nullable; set while `processing` |
| last_error_code | varchar(80) | nullable |
| dead_letter_reason | varchar(40) | nullable |
| is_replay | boolean | default false |
| created_at, updated_at | timestamptz | |
| completed_at | timestamptz | nullable; set on terminal states |

CHECK constraints encode the state machine: `(status = 'processing') = (lease_expires_at IS NOT
NULL)`, `(status IN ('succeeded','dead_letter','cancelled')) = (completed_at IS NOT NULL)`,
`(status = 'dead_letter') = (dead_letter_reason IS NOT NULL)`, `max_attempts BETWEEN 1 AND 10`,
`attempt_count >= 0`.

### `delivery_attempts`

| Column | Type | Notes |
|---|---|---|
| id | uuid PK | |
| delivery_id | uuid FK → deliveries | |
| attempt_number | smallint | unique with delivery_id |
| outcome | enum `attempt_outcome` | `in_progress`, `success`, `retryable_error`, `permanent_error`, `abandoned` |
| http_status | smallint | nullable |
| error_code | varchar(80) | nullable, normalized (`timeout`, `connect_error`, `http_503`, `url_rejected`, `dns_error`, `lease_expired`…) |
| error_message | varchar(200) | fixed text per `error_code`, never the URL or an exception text |
| response_excerpt | text | first 2048 bytes of the response, decoded leniently (invalid bytes and NUL → U+FFFD), at most 2048 characters |
| started_at | timestamptz | |
| finished_at | timestamptz | nullable |
| duration_ms | integer | nullable |

## Indexes

| Index | Purpose |
|---|---|
| `ingest_endpoints(token_hash)` unique | Ingest lookup |
| `ingest_endpoints(project_id, created_at DESC, id DESC)` | Listing + cursor pagination |
| `events(endpoint_id, received_at DESC, id DESC)` | Listing one endpoint + cursor pagination |
| `events(received_at DESC, id DESC)` | Listing without an endpoint filter |
| `events(external_event_id, endpoint_id)` unique **partial** `WHERE external_event_id IS NOT NULL` | Deduplication; list filter by id (hence the id first) |
| `deliveries(next_attempt_at)` partial `WHERE status IN ('pending','retry_scheduled')` | Claim due work |
| `deliveries(lease_expires_at)` partial `WHERE status = 'processing'` | Recover expired leases (migration `0007`) |
| `deliveries(created_at DESC, id DESC)` | Listing without filters |
| `deliveries(event_id, created_at DESC, id DESC)` | Event detail → deliveries; listing by event (replaces a plain `event_id` index) |
| `deliveries(destination_id, created_at DESC, id DESC)` | Per-destination listing; indexes the FK |
| `deliveries(event_id, destination_id)` unique **partial** `WHERE NOT is_replay` | One automatic delivery per event and destination; replays exempt |
| `delivery_attempts(delivery_id, attempt_number)` unique | Attempt history + integrity |
| `delivery_attempts(started_at)` | Statistics: attempts of a time window (migration `0010`) |

Validate with `EXPLAIN ANALYZE` once there is data; add indexes only when a query needs them.

## Deletion

- `events` → `deliveries` → `delivery_attempts` use `ON DELETE CASCADE`. Retention deletes only
  `events` rows and lets the cascade do the rest (ADR-0014). It needs no index of its own:
  `ix_events_received_at_id` finds old events and the foreign keys are indexed.
- Projects, endpoints and destinations with history are not hard-deleted in V1 (revoke/disable).
