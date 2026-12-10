## 0. Preconditions

- [x] 0.1 Confirm `document-error-responses` is implemented (`app/openapi.py` with `ADMIN_RESPONSES`, `ValidationProblemDetail` in `app/errors.py`, `api_router` carries `responses=ADMIN_RESPONSES`) and `event-delivery-summary` is implemented or explicitly postponed; confirm Lucas's answers to "Decisions for Lucas" and update spec/design first if any differs from the recommendation

## 1. Index and migration

- [x] 1.1 Add `Index("ix_delivery_attempts_started_at", started_at)` to `DeliveryAttempt.__table_args__` in `app/deliveries/models.py`
- [x] 1.2 Generate the migration (`docker compose run --rm api alembic revision --autogenerate -m "index delivery attempts started at"`), rename it to the repo convention `<date>_<NNNN>_index_delivery_attempts_started_at.py` with the next revision number after the current head, and review it by hand (only `create_index` / `drop_index`)
- [x] 1.3 Apply it (`alembic upgrade head`), then `alembic downgrade -1` and `upgrade head` again to verify both directions

## 2. Schemas and query dependencies

- [x] 2.1 Create `app/stats/__init__.py` and `app/stats/schemas.py` with `DeliveryStatusCounts`, `DeliveryCounts`, `OverviewDeliveries`, `LatencyStats`, `AttemptStats`, `StatsOverview`, `TimeseriesBucket`, `StatsTimeseries` (D6); reuse `event-delivery-summary`'s per-status counts model if it exists
- [x] 2.2 Add `StatsWindow` + `stats_window` dependency (defaults, UTC normalisation, `from < to`, max 366 days) raising `RequestValidationError` with fixed messages and `loc` `["query","to"]` / `["query","from"]` (D2)
- [x] 2.3 Add `StatsFilters` (`endpoint_id`, `destination_id`), the `Bucket` literal (`hour` default) and the timeseries dependency that computes the bucket count and rejects > 744 with `loc` `["query","bucket"]`
- [x] 2.4 Unit tests `tests/unit/test_stats_range.py`: default window (none / only `from` / only `to`), offset → UTC, inverted and equal bounds (`loc` `to`), 366 days OK / 367 days rejected (`loc` `from`), bucket counts (aligned, partial first/last, end on boundary, 744 OK / 745 rejected), and `DeliveryStatusCounts` fields equal the `DeliveryStatus` values

## 3. Service (SQL aggregation)

- [x] 3.1 `app/stats/service.py`: build the reusable filtered sources (events with optional endpoint filter and destination `EXISTS`; deliveries with optional events join; attempts with optional deliveries/events joins) per D3
- [x] 3.2 Implement `overview(session, window, filters) -> StatsOverview` as one statement (D4): `COUNT(*) FILTER` per `DeliveryStatus` value, retries, `count(duration_ms)`, `avg`, `percentile_cont(0.95)`; compute `success_rate` and rounding from the single row
- [x] 3.3 Implement `timeseries(session, window, filters, bucket) -> StatsTimeseries` as one statement (D5): `generate_series` over UTC wall time, `date_trunc(unit, ts, 'UTC')`, two grouped subqueries LEFT JOINed with `coalesce(..., 0)`, ordered by bucket start
- [x] 3.4 Run `EXPLAIN (ANALYZE, BUFFERS)` of both statements (with and without each filter) on seeded data and confirm the index usage expected in D7; note the result in the PR description

## 4. Router and wiring

- [x] 4.1 `app/stats/router.py`: `router = APIRouter(prefix="/stats", tags=["stats"])` with `GET /overview` (`response_model=StatsOverview`) and `GET /timeseries` (`response_model=StatsTimeseries`); thin routes calling the service
- [x] 4.2 Include it in `api_router` in `app/api.py`; check `/openapi.json` shows both operations with `from`/`to` (not `from_`), `200` schemas, `401`/`422`/`500` problem responses and no `404`
- [x] 4.3 Add Bruno requests `bruno/stats/folder.bru`, `bruno/stats/get-stats-overview.bru`, `bruno/stats/get-stats-timeseries.bru` (admin key through the environment variable) so `tests/unit/test_request_collection.py` keeps passing

## 5. Integration tests — overview (`tests/integration/test_stats_overview.py`)

- [x] 5.1 Counts match seeded data: events in and out of the window, deliveries in every status, `by_status` with zeros, `total`, `success_rate` `0.75`
- [x] 5.2 `success_rate` is `null` with only non-terminal deliveries; empty window returns all zeros, `null` rate and `null` latency
- [x] 5.3 Attempts: `total`, `retries` (`attempt_number > 1`), latency `avg`/`p95`/`sample_count` with an attempt without duration (expect `200.0` / `290.0` / `3`)
- [x] 5.4 Anchors: delivery created before the window with an attempt inside it (deliveries `0`, attempts `1`); half-open bounds (`from` included, `to` excluded)
- [x] 5.5 Status read at request time (update a delivery between two requests); replay counted as a separate delivery
- [x] 5.6 Filters: `endpoint_id`, `destination_id` (events counted through the `EXISTS` rule), both combined, unknown ids → `200` with zeros, malformed UUID → `422` with `loc` ending in the parameter
- [x] 5.7 Default window (no params) counts the event 2 h ago and not the one 30 h ago; `from`/`to` with `+02:00` are echoed in UTC
- [x] 5.8 Retention: an event deleted by a retention sweep is not counted; an old event kept because of a `retry_scheduled` delivery is counted
- [x] 5.9 Security: no key → `401` problem+json; response body contains no token, URL, payload marker, event id or delivery id

## 6. Integration tests — timeseries (`tests/integration/test_stats_timeseries.py`)

- [x] 6.1 Hourly: correct bucket count, ascending `start`, zero-filled middle bucket (all `by_status` members `0`), per-bucket event and delivery counts
- [x] 6.2 Daily: 3 buckets with a zero-filled middle day and per-bucket counts including `dead_letter`
- [x] 6.3 Partial first/last buckets count only in-window rows; `to` on a bucket boundary does not add a bucket
- [x] 6.4 Bucket sums equal the overview for the same window and filters
- [x] 6.5 Default (no params): `bucket` `hour`, 24 or 25 buckets
- [x] 6.6 Filters per bucket (`endpoint_id`, `destination_id`)
- [x] 6.7 Range errors: inverted range, window > 366 days, invalid `bucket` (`week`), 745 hourly buckets → each `422` `ValidationProblemDetail` with the specified `loc`; 744 hourly buckets → `200`
- [x] 6.8 Query budget: each stats request executes exactly one SQL statement (count statements with a SQLAlchemy `before_cursor_execute` listener)
- [x] 6.9 A stats request does not block a concurrent worker claim (same pattern as the `/metrics` scrape test)

## 7. Quality and docs

- [x] 7.1 Run `docker compose run --rm api pytest` (full suite, including the `document-error-responses` OpenAPI walker) and fix failures
- [x] 7.2 Run `ruff check . --fix` and `ruff format .`; clean
- [x] 7.3 `docs/api.md`: stats section (endpoints, parameters, anchors, filter rules, limits, example bodies, retention note, difference from `/metrics`)
- [x] 7.4 `docs/data-model.md`: document `ix_delivery_attempts_started_at` and why it exists
- [x] 7.5 `docs/roadmap.md`: add `delivery-stats` (frontend-readiness) and mark it done when archived
- [x] 7.6 `openspec validate delivery-stats --strict` passes; show Lucas the diff summary and wait for approval before archiving
