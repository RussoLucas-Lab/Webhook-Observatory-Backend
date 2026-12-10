## Context

- `GET /api/v1/events` (`app/events/router.py` → `service.list_page`) runs one statement:
  `events JOIN ingest_endpoints` (for `project_id`), the filters from `EventFilters`, then
  `app.pagination.paginate` (keyset on `(received_at, id)` DESC, `LIMIT limit + 1`). The body is
  `Page[EventSummary]` = `{items, next_cursor}`; there is **no total count** (ADR-0007).
- `GET /api/v1/events/{id}` (`service.get_detail`) runs the event query plus
  `deliveries.list_for_event` (all deliveries, oldest first).
- `deliveries.status` is the PostgreSQL enum `delivery_status` with exactly six values
  (`app/deliveries/models.py::DeliveryStatus`): `pending`, `processing`, `retry_scheduled`,
  `succeeded`, `dead_letter`, `cancelled`. Terminal: `succeeded`, `dead_letter`, `cancelled`
  (CHECK `completed_iff_terminal`). Cancel is only possible from `pending`/`retry_scheduled`.
- Replays insert a new `deliveries` row for the same `event_id` with `is_replay = true`; earlier rows
  are never modified (`replay` spec). Retention deletes events and cascades to deliveries.
- Existing indexes on `deliveries` (migration-defined, see `docs/data-model.md`):
  `ix_deliveries_due` (partial, status pending/retry_scheduled), `ix_deliveries_lease_expires_at`
  (partial, processing), `ix_deliveries_created_at_id`, **`ix_deliveries_event_id_created_at_id`
  `(event_id, created_at DESC, id DESC)`**, `ix_deliveries_destination_id_created_at_id`, and the
  partial unique `uq_deliveries_event_id_destination_id`. On `events`: `ix_events_received_at_id`,
  `ix_events_endpoint_id_received_at_id`, `uq_events_external_event_id_endpoint_id`.
- Auth: `/api/v1` router dependency (admin Bearer key) added in `app.api`; nothing changes there.

## Goals / Non-Goals

**Goals:**
- `delivery_summary` on list items and detail, with a single definition of `overall_status`.
- `delivery_status` filter evaluated in SQL, compatible with keyset pagination and other filters.
- A list request runs a constant number of queries (one), whatever `limit` is.

**Non-Goals:**
- Totals/counts on the list, backward pagination.
- Denormalized status on `events`, triggers, materialized views.
- Any change to the worker, ingest, cancel or replay write paths.

## Decisions

### D1. Response shape

```python
class OverallDeliveryStatus(StrEnum):
    NO_DELIVERIES = "no_deliveries"
    FAILED = "failed"
    IN_PROGRESS = "in_progress"
    SUCCEEDED = "succeeded"
    CANCELLED = "cancelled"

class DeliveryStatusCounts(BaseModel):   # one required int per DeliveryStatus value
    pending: int; processing: int; retry_scheduled: int
    succeeded: int; dead_letter: int; cancelled: int

class DeliverySummary(BaseModel):
    total: int
    by_status: DeliveryStatusCounts
    overall_status: OverallDeliveryStatus
```

`EventSummary` gains `delivery_summary: DeliverySummary`; `EventDetail` inherits it. A unit test
asserts `DeliveryStatusCounts.model_fields` equals the set of `DeliveryStatus` values, so a new
status cannot be added to the enum without updating the summary.
*Alternative:* `dict[DeliveryStatus, int]` — weaker OpenAPI types ("Decisions for Lucas" #4).

### D2. The `overall_status` rule (priority order)

| # | Condition (counts over all deliveries of the event, replays included) | `overall_status` |
|---|---|---|
| 1 | `total = 0` | `no_deliveries` |
| 2 | `dead_letter > 0` | `failed` |
| 3 | `pending + processing + retry_scheduled > 0` | `in_progress` |
| 4 | `succeeded > 0` | `succeeded` |
| 5 | otherwise (all `cancelled`) | `cancelled` |

Why this order: `dead_letter` is the only state that needs human action, so it wins (even over a
running replay). `processing` counts as active: it is in flight under a lease and will end in
another state. `cancelled` is an operator decision, so it never escalates an otherwise successful
event; only "everything cancelled" is reported as such.

Replays: counted like any delivery. A dead-lettered event stays `failed` after a successful replay
(`by_status.succeeded` shows the recovery). Alternative "latest delivery per destination" is
recorded in "Decisions for Lucas" #1.

### D3. One statement: LEFT JOIN LATERAL aggregate + SQL `CASE`

The rule is written **once**, as SQL, and used for both the summary and the filter:

```sql
SELECT e.id, e.endpoint_id, ie.project_id, …, e.received_at,
       s.pending, s.processing, s.retry_scheduled, s.succeeded, s.dead_letter, s.cancelled,
       s.total, s.overall_status
FROM events e
JOIN ingest_endpoints ie ON ie.id = e.endpoint_id
CROSS JOIN LATERAL (
    SELECT c.*,
           CASE
             WHEN c.total = 0 THEN 'no_deliveries'
             WHEN c.dead_letter > 0 THEN 'failed'
             WHEN c.pending + c.processing + c.retry_scheduled > 0 THEN 'in_progress'
             WHEN c.succeeded > 0 THEN 'succeeded'
             ELSE 'cancelled'
           END AS overall_status
    FROM (
        SELECT count(*)                                            AS total,
               count(*) FILTER (WHERE d.status = 'pending')         AS pending,
               count(*) FILTER (WHERE d.status = 'processing')      AS processing,
               count(*) FILTER (WHERE d.status = 'retry_scheduled') AS retry_scheduled,
               count(*) FILTER (WHERE d.status = 'succeeded')       AS succeeded,
               count(*) FILTER (WHERE d.status = 'dead_letter')     AS dead_letter,
               count(*) FILTER (WHERE d.status = 'cancelled')       AS cancelled
        FROM deliveries d
        WHERE d.event_id = e.id
    ) c
) s
WHERE <existing filters>
  [AND s.overall_status = :delivery_status]          -- only when the filter is given
  [AND (e.received_at, e.id) < (:cursor_t, :cursor_id)]
ORDER BY e.received_at DESC, e.id DESC
LIMIT :limit + 1;
```

Notes:
- An aggregate without `GROUP BY` always returns exactly one row (`count(*) = 0` when there are no
  deliveries), so `CROSS JOIN LATERAL` never drops an event; `LEFT JOIN LATERAL … ON true` is
  equivalent and also acceptable.
- In SQLAlchemy: build the inner aggregate with `select(func.count().filter(Delivery.status == …)
  .label(…), …).where(Delivery.event_id == Event.id)`, wrap it with the `case(...)` column, then
  `.lateral()` and `join(..., true())`. The `paginate` helper is reused unchanged (it only adds the
  keyset `WHERE`, `ORDER BY` and `LIMIT`), so the cursor stays `(received_at, id)`.
- Status literals in SQL come from `DeliveryStatus` members, never hand-typed strings, and
  `OverallDeliveryStatus` values are the `CASE` outputs.
- Mapping row → `DeliverySummary` is a small function in `app/events/service.py`; it does **not**
  re-derive `overall_status` (it reads the SQL value), so there is one definition of the rule.
- Detail: `get_detail` reuses the same lateral subquery in its event query (still one event query
  + the existing deliveries query; no new round trip). The spec requires the summary to match the
  `deliveries` list; a test checks it.

*Alternative B (rejected as default):* page query + one `SELECT event_id, status, count(*) FROM
deliveries WHERE event_id = ANY(:ids) GROUP BY event_id, status`, rule in Python, and the filter as
`EXISTS`/`NOT EXISTS` predicates, e.g. `failed` = `EXISTS(dead_letter)`, `in_progress` =
`NOT EXISTS(dead_letter) AND EXISTS(pending|processing|retry_scheduled)`, `no_deliveries` =
`NOT EXISTS(any)`. Two queries and the rule written twice (SQL predicates + Python), which can drift.

### D4. How the plan behaves and why no index/migration is needed

- **No filter:** PostgreSQL walks `ix_events_received_at_id` (or `ix_events_endpoint_id_received_at_id`
  with `endpoint_id`) in order and evaluates the lateral subquery as the inner side of a nested
  loop, once per produced row; `LIMIT` stops it after `limit + 1` rows. Each evaluation is an index
  scan on `ix_deliveries_event_id_created_at_id` (leading column `event_id`) plus heap reads of the
  few matching rows to read `status`. Cost ≈ `(limit + 1) × (deliveries per event)`.
- **With `delivery_status`:** the predicate is on the lateral output, so events are scanned in the
  same order until `limit + 1` match. For common values (`succeeded`) this is close to the unfiltered
  cost; for rare values (`failed`) it can scan many events. This is inherent to filtering on a
  derived per-event value without denormalizing; acceptable for this project's volume.
- **Index:** none added. An event has few deliveries (one per linked active destination plus
  replays), so the existing `(event_id, …)` index is selective enough; an `(event_id, status)` index
  would only save a few heap reads. A task runs `EXPLAIN (ANALYZE, BUFFERS)` on seeded data to confirm
  the plan uses `ix_deliveries_event_id_created_at_id` and a nested loop with early stop; if it does
  not, stop and ask before adding an index (that would add an Alembic migration).
- **Migration:** none (no schema change).

### D5. Filter parameter

`EventFilters` gains `delivery_status: OverallDeliveryStatus | None = None`. FastAPI validates the
enum, so an unknown value (`dead_letter`, `FAILED`, empty) becomes the existing `422` problem+json
with `loc` `["query", "delivery_status"]` — no custom code. Exact, case-sensitive values.

### D6. Query-count guarantee and its test

The list route runs exactly one SQL statement (admin auth does not touch the database). Test
mechanism: register a SQLAlchemy `before_cursor_execute` listener on
`app.state.engine.sync_engine` (via `sqlalchemy.event.listen`, removed in a `finally`), count
statements per request, and assert the count for `limit=5` equals the count for `limit=50` (and is
`1`) with 60 seeded events of three deliveries each, with and without `delivery_status`. The detail
route keeps its two statements; the same counter asserts it.

### D7. Transactions and consistency

Read-only, one statement per page under READ COMMITTED: each page's summaries are a consistent
snapshot of that statement. Between pages, deliveries may change state (the worker runs
concurrently), so with `delivery_status` an event can leave or enter the filter between pages. The
keyset cursor is on immutable `(received_at, id)`, so no event is returned twice; an event whose
status changes mid-iteration may be missed or included — the same "live list" semantics as today.
No locks are taken; no outbound I/O.

### D8. OpenAPI error responses

The list and detail routes declare their error responses (401, 404 for the detail, 422) with the
shared response helpers introduced by `document-error-responses`, implemented before this change.

## Implementation notes

- **Query plan** (D4 confirmed; 1,000 events with 3 deliveries each, `limit` 50): nested loop over
  `ix_events_received_at_id` that stops after 51 events, one lookup per event on
  `ix_deliveries_event_id_created_at_id`. No filter and `delivery_status=succeeded`: about 0.5 ms.
  `delivery_status=failed` with no match (worst case) reads all 1,000 events: about 5 ms. No index
  added.
- **`DeliveryStatusCounts` lives in `app/deliveries/schemas.py`**, shared with `app/stats`, not in
  `app/events/schemas.py` as D1 says: `delivery-stats` landed first with an identical model, and two
  models with one name make FastAPI publish both under module-path names.
- **Two replay tests** compared the whole event detail before and after a replay. They now leave out
  `delivery_summary` as they already did `deliveries`; the stored event is still compared.
- **Error responses** (D8) were already declared by `document-error-responses`; no router change.

## Risks / Trade-offs

- [Sticky `failed` after a successful replay may confuse users] → documented rule and scenario;
  `by_status` shows the recovery; Lucas decides (#1); a later change can switch to "latest per
  destination".
- [Rare-value filter scans many events on a large table] → acceptable at lab scale; `EXPLAIN` task;
  future option: denormalized column (needs an ADR, not in this change).
- [`DeliveryStatus` gains a value later and the summary silently ignores it] → unit test comparing
  `DeliveryStatusCounts` fields with the enum; the `CASE` falls to `cancelled` only after explicit
  checks, so a new status would be caught by the test first.
- [Rule duplicated between SQL and Python] → avoided: Python reads `overall_status` from SQL.
- [Response size grows] → a small fixed-size object per item (≈ 150 bytes); negligible at `limit` ≤ 200.

## Migration Plan

No database migration. Deploy is a normal API rebuild; the change is additive, so existing clients
keep working. Rollback = redeploy the previous image.

## Open Questions

See "Decisions for Lucas" in `proposal.md` (replay semantics, `failed` vs `in_progress` priority,
`cancelled` handling, `by_status` shape, query strategy, index/denormalization).
