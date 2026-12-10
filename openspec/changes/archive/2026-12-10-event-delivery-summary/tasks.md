## 0. Preconditions

- [x] 0.1 Confirm Lucas approved the proposal and answered "Decisions for Lucas" (update proposal/design/specs if any answer differs from the recommendation)
- [x] 0.2 Confirm `document-error-responses` is implemented and archived (this change uses its shared error-response helpers)

## 1. Schemas

- [x] 1.1 Add `OverallDeliveryStatus` (StrEnum: `no_deliveries`, `failed`, `in_progress`, `succeeded`, `cancelled`), `DeliveryStatusCounts` (six required `int` fields, one per `DeliveryStatus` value) and `DeliverySummary` (`total`, `by_status`, `overall_status`) in `app/events/schemas.py`
- [x] 1.2 Add `delivery_summary: DeliverySummary` to `EventSummary` (inherited by `EventDetail`); keep every existing field unchanged
- [x] 1.3 Add `delivery_status: OverallDeliveryStatus | None = None` to `EventFilters`
- [x] 1.4 Unit test: `DeliveryStatusCounts` field names equal the set of `DeliveryStatus` values, and `OverallDeliveryStatus` has exactly the five values

## 2. Query (service)

- [x] 2.1 In `app/events/service.py`, build the lateral aggregate over `deliveries` (`count(*)` plus `count(*) FILTER (WHERE status = …)` per `DeliveryStatus` member) and the `overall_status` `CASE` in the priority order of design D2, as one reusable selectable
- [x] 2.2 `list_page`: join the lateral subquery, select its columns, add `WHERE overall_status = :value` when `filters.delivery_status` is set, keep `paginate` unchanged; map each row to `EventSummary` with `DeliverySummary` read from the row (no Python re-derivation of the rule)
- [x] 2.3 `get_detail`: reuse the same lateral subquery in the event query; keep `deliveries.list_for_event` as is
- [x] 2.4 Run `EXPLAIN (ANALYZE, BUFFERS)` on the list query with ~1,000 seeded events (with and without `delivery_status`) and confirm a nested loop with early stop on `ix_events_received_at_id` and index scans on `ix_deliveries_event_id_created_at_id`; if the plan needs a new index, stop and ask Lucas before writing a migration. Note the result in the change (design D4)

## 3. Router / OpenAPI

- [x] 3.1 Declare the error responses of `GET /events` (401, 422) and `GET /events/{event_id}` (401, 404, 422) with the shared helpers introduced by `document-error-responses`; confirm `/openapi.json` shows `delivery_summary`, `DeliveryStatusCounts` with six required integers, and the `delivery_status` query enum
- [x] 3.2 Confirm the OpenAPI walk test from `document-error-responses` still passes for the event routes

## 4. Tests — `overall_status` (one per case, `tests/integration/test_events.py` or a new `test_event_delivery_summary.py`)

- [x] 4.1 No deliveries → `no_deliveries`, all six counts `0`, `total` `0` (list and detail)
- [x] 4.2 `dead_letter` + `succeeded` → `failed`, counts correct, zeros present for the other four
- [x] 4.3 `dead_letter` + `retry_scheduled` → `failed` (failed wins over in progress)
- [x] 4.4 `pending` + `succeeded`, `processing` alone, `retry_scheduled` + `cancelled` → `in_progress` each
- [x] 4.5 All `succeeded` → `succeeded`; `succeeded` + `cancelled` → `succeeded`
- [x] 4.6 All `cancelled` (cancel two `pending` deliveries through `POST /deliveries/{id}/cancel`) → `cancelled`
- [x] 4.7 Replays: dead-lettered event replayed and delivered → `total` `2`, `failed`; never-delivered event with a pending replay → `in_progress`
- [x] 4.8 Summary reflects current state: `pending` → worker delivers (or status set via test helper) → `succeeded`
- [x] 4.9 Detail summary equals list item summary and matches the statuses in `deliveries`
- [x] 4.10 Security: `delivery_summary` has exactly `total`, `by_status`, `overall_status`; response contains no destination URL or auth header value
- [x] 4.11 Update the existing "List item shape" test to expect `delivery_summary` in the exact key set

## 5. Tests — filter and pagination

- [x] 5.1 Each of the five `delivery_status` values returns exactly the matching events and every item's `overall_status` equals the filter
- [x] 5.2 Filter combined with `endpoint_id` (and one other existing filter) uses AND
- [x] 5.3 Pagination with the filter: 5 `failed` + 4 `succeeded` interleaved, `limit=2` → pages of 2, 2, 1, every `failed` event exactly once, newest first, no `succeeded` event, last `next_cursor` `null`
- [x] 5.4 No match → `200` with `{"items": [], "next_cursor": null}`
- [x] 5.5 Invalid values (`dead_letter`, `FAILED`, empty) → `422` problem+json with `loc` ending in `"delivery_status"`, body validated against the shared validation-error model
- [x] 5.6 Unauthenticated filtered list → `401` with no event data

## 6. Tests — bounded query count

- [x] 6.1 Add a test helper/fixture that counts SQL statements with a SQLAlchemy `before_cursor_execute` listener on `app.state.engine.sync_engine` (`sqlalchemy.event.listen`, removed in `finally`)
- [x] 6.2 Seed 60 events with three deliveries each; assert `GET /events?limit=5` and `?limit=50` run the same number of statements (expected `1`), with and without `delivery_status=in_progress`; assert the detail route's count is constant too

## 7. Quality and docs

- [x] 7.1 Run the full suite (`docker compose run --rm api pytest` / `uv run pytest`) — all green
- [x] 7.2 `ruff check . --fix` and `ruff format .` clean
- [x] 7.3 Update `docs/api.md` (Events: `delivery_summary` shape, `overall_status` rule, `delivery_status` filter) and `docs/domain.md` if it describes event-level status
- [x] 7.4 Add `event-delivery-summary` to `docs/roadmap.md` (frontend-readiness entry) with status 🟨, then ✅ on archive
- [x] 7.5 `openspec validate event-delivery-summary --strict` passes; show Lucas the diff summary and wait for OK before archiving
