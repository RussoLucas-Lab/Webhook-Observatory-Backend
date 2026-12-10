## Why

The frontend needs a dashboard: how many webhooks arrived, how many deliveries succeeded or failed,
how often the worker had to retry, and how slow destinations are, over a time window and as a chart.
Today the only aggregate view is Prometheus `/metrics` (process-local counters since start plus two
queue gauges, no time window, no per-endpoint or per-destination breakdown), so a real dashboard is
impossible without the client paging through every event and delivery.

This change is not in `docs/roadmap.md`: it comes from `docs/FRONTEND_READINESS.md` (Change 3). A
task adds it to the roadmap. It is implemented after `document-error-responses` (its error contract
and `app/openapi.py` helpers) and after `event-delivery-summary`.

### How this differs from `/metrics`

| | `GET /metrics` (existing) | `/api/v1/stats/*` (this change) |
|---|---|---|
| Audience | Prometheus scraper / ops | Frontend dashboard |
| Source | In-process counters (reset on restart) + 2 live DB gauges | SQL aggregates over stored rows |
| Time window | None (monotonic counters) | Any `from`/`to` within the limits |
| Breakdown | Closed label sets, never ids | Optional `endpoint_id` / `destination_id` filters |
| Format | Prometheus text | JSON (Pydantic models in OpenAPI) |

Nothing in `/metrics` changes; the two are complementary.

## What Changes

- New feature module `app/stats/` (`router.py`, `schemas.py`, `service.py`; no models) mounted
  under `api_router`, so both routes are admin-only and inherit `ADMIN_RESPONSES` (401/422/500).
- `GET /api/v1/stats/overview?from=&to=&endpoint_id=&destination_id=` returns, for the window:
  - `events_received`;
  - `deliveries.total`, `deliveries.by_status` (all six real statuses: `pending`, `processing`,
    `retry_scheduled`, `succeeded`, `dead_letter`, `cancelled`, zeros included) and
    `deliveries.success_rate` = `succeeded / (succeeded + dead_letter)`, `null` when that
    denominator is `0`;
  - `attempts.total`, `attempts.retries` (attempts with `attempt_number > 1`) and
    `attempts.latency_ms` `{avg, p95, sample_count}` from the stored `delivery_attempts.duration_ms`
    (latency **is** available: the column exists and is filled for every attempt that sent a request).
- `GET /api/v1/stats/timeseries?from=&to=&bucket=hour|day&endpoint_id=&destination_id=` returns
  ordered, zero-filled UTC buckets, each with `events_received` and `deliveries {total, by_status}`.
- Shared range rules: UTC, default window = last 24 hours, `from < to`, max range 366 days, max 744
  buckets, `bucket` limited to `hour`/`day`; every violation is a `422` `ValidationProblemDetail`
  with `errors[].loc` naming the parameter.
- Explicit time anchors: events by `events.received_at`, deliveries by `deliveries.created_at`,
  attempts by `delivery_attempts.started_at`.
- Aggregation is done in PostgreSQL in a single statement per request (`date_trunc(..., 'UTC')`,
  `COUNT(*) FILTER (WHERE ...)`, `percentile_cont`, `generate_series`); no Python loops over rows.
- One new index, `ix_delivery_attempts_started_at`, with its Alembic migration (attempts have no
  time index today). Events and deliveries are already covered by existing indexes.
- Tests for counts, buckets, zero-filling, filters and range errors; docs updated.

### Non-goals

- No new columns, tables or materialized views; no caching; no change to `/metrics`.
- No `project_id` filter, per-status latency, per-destination breakdown lists or "top N" tables
  (possible future change; see Decisions).
- No time zones other than UTC; no bucket sizes other than `hour` and `day`.
- No change to existing response bodies or to retention.

## Capabilities

### New Capabilities
- `delivery-stats`: admin-only aggregate statistics over stored events, deliveries and attempts — the
  overview and timeseries endpoints, their window/bucket rules, filters, metric definitions and
  error responses.

### Modified Capabilities
- (none) — `metrics`, `events`, `deliveries` and `data-retention` requirements are unchanged; the
  effect of retention on statistics is specified inside `delivery-stats`.

## Impact

- Code: new `app/stats/{__init__,router,schemas,service}.py`; `app/api.py` (include the router);
  `app/deliveries/models.py` (index declaration). Possibly move the `Timestamp` query type from
  `app/events/schemas.py` to a shared place, or import it as is.
- Database: one Alembic migration adding `ix_delivery_attempts_started_at` (non-unique btree). No
  data change.
- API: two new read-only `GET` operations; `/openapi.json` gains their response schemas. No breaking
  change.
- Tests: `tests/integration/test_stats_overview.py`, `tests/integration/test_stats_timeseries.py`,
  `tests/unit/test_stats_range.py`; the `document-error-responses` OpenAPI walker covers the new
  routes automatically.
- Bruno: two new requests under `bruno/stats/` (required by the collection coverage test).
- Docs: `docs/api.md` (stats section), `docs/data-model.md` (new index), `docs/roadmap.md` (new
  entry), `docs/EXPLORE_RESULT.md` (sample responses, at the end of the frontend-readiness work). No
  ADR needed unless decision 2 goes to option B.
- Retention: rows older than `RETENTION_DAYS` (default 7) are deleted with their deliveries and
  attempts, so windows reaching further back report what is still stored, not history.

## Decisions for Lucas

1. **Which timestamp anchors delivery counts?**
   - A. `deliveries.created_at` (cohort view: "of the deliveries created in this window, how many are
     in each status *now*"). Every delivery has it; all six statuses can be counted; existing
     indexes cover it (`ix_deliveries_created_at_id`, `ix_deliveries_destination_id_created_at_id`).
   - B. `deliveries.completed_at` (outcome view: "what finished in this window"). Only terminal
     statuses have it, so `pending`/`processing`/`retry_scheduled` would always be `0`, and it
     needs a new index.
   - **Recommendation: A.** It answers the dashboard question ("what happened to the traffic of
     this window") and keeps `by_status` complete. The trade-off: counts of a recent window keep
     changing until its deliveries finish — that is documented in the spec.

2. **Which timestamp anchors attempts (totals, retries, latency)?**
   - A. `delivery_attempts.started_at`, plus a new index `ix_delivery_attempts_started_at`
     (migration). Measures worker activity and destination latency *in the window*.
   - B. Attempts of the deliveries anchored in the window (joined through `deliveries.created_at`),
     no migration: the existing unique `(delivery_id, attempt_number)` index serves the join.
   - **Recommendation: A.** Latency "in the last hour" should mean requests sent in the last hour;
     a retry 3 hours after creation belongs where it happened. The index is cheap (one insert per
     attempt, table bounded by retention).

3. **How does `destination_id` affect `events_received`?** Events have no destination.
   - A. Ignore it: `events_received` counts all events in the window (still filtered by
     `endpoint_id`).
   - B. Count only events that have at least one delivery to that destination (any delivery,
     replays included).
   - C. Return `null` for `events_received` when `destination_id` is set.
   - **Recommendation: B.** With a destination filter the whole dashboard is about "traffic routed
     to D", and B keeps `events_received` comparable to the delivery counts. It is a semi-join on
     the existing `ix_deliveries_event_id_created_at_id` index.

4. **Success rate denominator.**
   - A. `succeeded / (succeeded + dead_letter)` — cancelled deliveries excluded (an operator
     decision, not a destination failure); non-terminal excluded (not decided yet). `null` when
     the denominator is `0`.
   - B. `succeeded / (succeeded + dead_letter + cancelled)`.
   - C. `succeeded / total`.
   - **Recommendation: A.** It measures delivery reliability only, and does not drop while
     deliveries are merely in flight (C) or because someone cancelled one (B).

5. **Limits: constants or settings?**
   - A. Module constants: max range 366 days, max 744 buckets (31 days of hours).
   - B. New settings `STATS_MAX_RANGE_DAYS` / `STATS_MAX_BUCKETS` in `app/config.py`.
   - **Recommendation: A.** They protect the database and the response size, not a deployment
     choice; fewer knobs. Easy to promote to settings later.

6. **Add a `project_id` filter now?** The event list already has one, and a per-project dashboard
   is natural.
   - A. Not in this change (scope as written in `FRONTEND_READINESS.md`).
   - B. Add it now (events join `ingest_endpoints`; deliveries through events).
   - **Recommendation: A**, as a possible future change: keeps this change small; the spec and
     design are written without it.

7. **Tell the client about retention in the response?**
   - A. No; document it in the spec and `docs/api.md`.
   - B. Add `retention_days` (or `oldest_available_at`) to both responses so the UI can grey out
     purged periods.
   - **Recommendation: A** for now; B is additive and can come with the frontend if needed.
