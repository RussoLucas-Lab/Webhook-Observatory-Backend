## Why

The event list (`GET /api/v1/events`) returns metadata only, so a frontend cannot show whether an
event was delivered, failed or is still retrying without one extra `GET /api/v1/deliveries?event_id=`
call per row (gap G5 in `docs/EXPLORE_RESULT.md`). The main screen of the UI needs that status at a
glance, and the operator needs to filter "show me the failed events". This is Change 2 of
`docs/FRONTEND_READINESS.md`.

## What Changes

- Add a `delivery_summary` object to every event list item and to the event detail:
  `{ "total": <int>, "by_status": { ...one integer per delivery status... }, "overall_status": <value> }`.
  `by_status` always has all six real delivery statuses — `pending`, `processing`,
  `retry_scheduled`, `succeeded`, `dead_letter`, `cancelled` — zeros included.
- Define `overall_status` with an explicit priority rule over the real statuses. Values:
  `no_deliveries`, `failed`, `in_progress`, `succeeded`, `cancelled`.
  1. no deliveries → `no_deliveries`
  2. any `dead_letter` → `failed`
  3. else any `pending`, `processing` or `retry_scheduled` → `in_progress`
  4. else any `succeeded` → `succeeded` (the rest, if any, are `cancelled`)
  5. else (every delivery is `cancelled`) → `cancelled`
- Replays are deliveries (`is_replay = true`) of the same event, so they are counted like any other
  delivery. Consequence: a `dead_letter` delivery keeps the event `failed` even after a successful
  replay; `by_status.succeeded` shows the recovery. (See "Decisions for Lucas" #1.)
- Add an optional list filter `delivery_status=<overall_status>`, combined with AND with the existing
  filters (`endpoint_id`, `project_id`, `external_event_id`, `from`, `to`) and with the existing
  keyset cursor pagination. An unknown value → `422` problem+json with `errors[].loc` ending in
  `"delivery_status"`.
- Performance: the summary and the filter are computed in SQL, in the same statement that reads the
  page (no N+1, no extra query per row). No new index and no migration: the existing
  `ix_deliveries_event_id_created_at_id` serves the per-event lookup (justified in `design.md`).
- Additive only: no existing event field changes, is renamed or removed. Not **BREAKING**, except
  that the spec's "exactly these keys" list for list items grows by one member.

Note on "pagination totals": the event list has no totals or counts — the pagination contract is
`{items, next_cursor}` with no `COUNT` (ADR-0007). This change does not add totals; the requirement
becomes "with the filter, cursor pagination returns every matching event exactly once and only
matching events".

Non-goals:
- No `total` count on the list, no backward pagination (gap G11 stays open).
- No per-destination breakdown in the summary (the detail's `deliveries` already has it).
- No denormalized status column on `events`, no triggers, no change to the worker or ingest paths.
- No new delivery statuses and no change to the delivery state machine.
- Statistics / time series are Change 3 (`delivery-stats`).

## Capabilities

### New Capabilities

_None._ The summary is part of how events are represented and listed, so it belongs to `events`.

### Modified Capabilities

- `events`: the event summary representation gains `delivery_summary` (list items and detail); a new
  requirement defines the summary and the `overall_status` rule; the list gains the
  `delivery_status` filter; the detail requires the summary to agree with its `deliveries` list.

## Impact

- Code: `app/events/schemas.py` (new `DeliveryStatusCounts`, `DeliverySummary`,
  `OverallDeliveryStatus`; new field on `EventSummary`; new `delivery_status` on `EventFilters`),
  `app/events/service.py` (`list_page`, `get_detail`), `app/events/router.py` (error responses).
  No change to `app/deliveries/*`, the worker, ingest or the pagination helper.
- API / OpenAPI: additive response field and one new optional query parameter on
  `GET /api/v1/events`; additive field on `GET /api/v1/events/{event_id}`. Error responses are
  declared with the shared helpers introduced by `document-error-responses`, which is implemented
  first.
- Database: none (no migration, no index). Query plan checked with `EXPLAIN` as a task.
- Docs: `docs/api.md` (Events section), `docs/roadmap.md` (new entry, status), `docs/domain.md` if it
  describes event states. `docs/EXPLORE_RESULT.md` is refreshed after all three frontend-readiness
  changes, as `docs/FRONTEND_READINESS.md` says. No ADR change; an ADR is only needed if Lucas picks
  a non-default option below (e.g. a denormalized column).
- Depends on: `document-error-responses` (shared error-response declarations).

## Decisions for Lucas

1. **How do replays affect `overall_status`?**
   - A. *(Recommended)* Count every delivery of the event, replays included; `failed` wins over
     everything. A successful replay of a dead-lettered event leaves it `failed`, with
     `by_status.succeeded` > 0 showing the recovery. Simple, auditable (matches the detail's
     `deliveries` list one-to-one), and the filter is a plain SQL predicate.
   - B. Only the newest delivery per destination counts (`DISTINCT ON (destination_id)`), so a
     successful replay clears `failed`. Closer to "is this event OK now?", but `total`/`by_status`
     would no longer match the detail list (or would need a second set of counts), and the SQL and
     the filter get noticeably harder.
   - Why A: honest history, one definition, easy to test; B can be a later change once the UI shows
     whether the "sticky failed" is actually a problem.
2. **Priority between `failed` and `in_progress`.**
   - A. *(Recommended)* `failed` first (as in the brief): any `dead_letter` makes the event `failed`
     even while another delivery or a replay is still running. The operator's attention goes to
     what definitely broke.
   - B. `in_progress` first: the event is "not settled yet" while anything is active.
   - Why A: a dead letter is final and needs action; "in progress" can hide it for minutes.
3. **`cancelled` handling.**
   - A. *(Recommended)* `cancelled` only when *every* delivery is `cancelled`; a mix of `succeeded` and
     `cancelled` is `succeeded` (cancel is an operator decision, not a failure).
   - B. Treat any `cancelled` as `failed`-like ("not everything was delivered").
   - C. Drop the `cancelled` overall value and report all-cancelled as `succeeded`/`no_deliveries`.
   - Why A: keeps operator intent visible without raising false alarms.
4. **Shape of `by_status` in OpenAPI.**
   - A. *(Recommended)* A model with six required integer fields (one per status). Generated frontend
     types are exact and every key is guaranteed present.
   - B. `dict[DeliveryStatus, int]` (an object with enum keys). Fewer lines, but generators often
     type it as `Record<string, number>`, and "zeros included" is not visible in the schema.
5. **Query strategy.**
   - A. *(Recommended)* One statement: page query `LEFT JOIN LATERAL` an aggregate over the event's
     deliveries (`count(*) FILTER (WHERE status = …)`) with `overall_status` as a SQL `CASE`; the filter
     is a `WHERE` on that same expression. One query per request, one definition of the rule.
   - B. Page query + one `GROUP BY event_id, status` query for the page's ids, rule in Python, filter
     as separate `EXISTS` predicates. Two queries and the rule written twice (SQL and Python).
6. **Index / denormalization.**
   - A. *(Recommended)* No new index, no migration: `ix_deliveries_event_id_created_at_id` already
     finds an event's deliveries, and an event has few (one per linked destination plus replays).
     Known limit: a rare `delivery_status` filter on a huge table scans many events before filling a
     page; acceptable at this project's scale.
   - B. Add `(event_id, status)` index (index-only counts). Marginal gain now; revisit with `EXPLAIN
     ANALYZE` on real volume.
   - C. Denormalized `events.delivery_overall_status` kept by the worker/ingest/cancel/replay. Makes the
     filter indexable but adds writes to every hot path and a consistency problem; needs an ADR.
     Not recommended for this change.
