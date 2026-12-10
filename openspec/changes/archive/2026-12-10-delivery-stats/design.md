## Context

Data available today (real code):

| Table | Anchor column | Other columns used | Existing indexes that help |
|---|---|---|---|
| `events` | `received_at timestamptz` | `endpoint_id` | `ix_events_received_at_id (received_at DESC, id DESC)`, `ix_events_endpoint_id_received_at_id (endpoint_id, received_at DESC, id DESC)` |
| `deliveries` | `created_at timestamptz` | `event_id`, `destination_id`, `status` (`delivery_status` enum: `pending`, `processing`, `retry_scheduled`, `succeeded`, `dead_letter`, `cancelled`), `is_replay`, `completed_at` (terminal only) | `ix_deliveries_created_at_id`, `ix_deliveries_destination_id_created_at_id`, `ix_deliveries_event_id_created_at_id` |
| `delivery_attempts` | `started_at timestamptz` | `delivery_id`, `attempt_number`, `outcome`, `duration_ms int NULL`, `finished_at` | only `uq_delivery_attempts_delivery_id_attempt_number (delivery_id, attempt_number)` |

- Events link to endpoints (`events.endpoint_id`), not to destinations. Deliveries link to both the
  event and the destination. Attempts link to the delivery.
- `duration_ms` **is stored**: the worker sets it for every attempt that sent a request, and leaves it
  `NULL` when nothing was sent (rejected URL, DNS failure, unreadable auth header) and for
  `abandoned` attempts. So avg/p95 latency needs no new column.
- Retention (`app/worker/retention.py`, ADR-0014) deletes events older than `RETENTION_DAYS` unless
  they have a non-terminal delivery; deliveries and attempts go with them (`ON DELETE CASCADE`).
- Admin routes: `api_router = APIRouter(prefix="/api/v1", dependencies=[Depends(require_admin)])`
  in `app/api.py`. After `document-error-responses` it also carries `responses=ADMIN_RESPONSES`
  (401/422/500, problem+json).
- 422 bodies: `app/errors.py:_validation_error` turns any `RequestValidationError` into a
  `ValidationProblemDetail` (`errors: [{loc, msg}]`, no `input`). Hand-raised validation errors
  already exist (`app/pagination.py` raises `RequestValidationError([{"type": "value_error", "loc":
  ("query", "cursor"), "msg": "Invalid cursor."}])`).
- Query timestamps: `app/events/schemas.py:Timestamp` (`AwareDatetime` that rejects bare numbers)
  is what the event list uses for `from`/`to`, with the same half-open `[from, to)` semantics.

The spec encodes the **recommended** options of the proposal's "Decisions for Lucas". If Lucas picks
another option, the spec and this design are updated before implementation.

## Goals / Non-Goals

**Goals:**
- Two read-only admin endpoints answering in **one SQL statement each**, with all aggregation in
  PostgreSQL.
- Unambiguous definitions (anchor timestamp, window, bucket alignment, formulas) that the frontend
  can rely on and tests can pin down.
- Responses fully typed in OpenAPI and errors following the `document-error-responses` contract.

**Non-Goals:**
- No caching, materialized views, rollup tables or new columns.
- No change to `/metrics`, to retention or to existing response bodies.
- No `project_id` filter, no time zones other than UTC.

## Decisions

### D1. Module layout

```
app/stats/__init__.py
app/stats/schemas.py   # response models + StatsWindow/StatsFilters query dependencies
app/stats/service.py   # SQLAlchemy Core statements, one per endpoint
app/stats/router.py    # router = APIRouter(prefix="/stats", tags=["stats"])
```

`app/api.py`: `api_router.include_router(stats_router)`. No per-route `responses=`: the operations
have no path id (no `404`) and no conflict (no `409`); `ADMIN_RESPONSES` already covers 401/422/500,
and the `document-error-responses` walker test checks them automatically.

### D2. Window, filters and bucket validation (dependencies)

```python
MAX_RANGE = timedelta(days=366)
MAX_BUCKETS = 744
DEFAULT_RANGE = timedelta(hours=24)

@dataclass(frozen=True)
class StatsWindow:
    from_: datetime   # UTC
    to: datetime      # UTC

def stats_window(
    from_: Annotated[Timestamp | None, Query(alias="from")] = None,
    to: Timestamp | None = None,
) -> StatsWindow:
    to_ = datetime.now(UTC) if to is None else to.astimezone(UTC)
    start = to_ - DEFAULT_RANGE if from_ is None else from_.astimezone(UTC)
    if start >= to_:        -> _invalid("to", "Must be later than `from`.")
    if to_ - start > MAX_RANGE: -> _invalid("from", "The window must not be longer than 366 days.")
    return StatsWindow(start, to_)

def _invalid(param: str, msg: str) -> NoReturn:
    raise RequestValidationError([{"type": "value_error", "loc": ("query", param), "msg": msg}])

@dataclass(frozen=True)
class StatsFilters:
    endpoint_id: UUID | None = None
    destination_id: UUID | None = None

Bucket = Literal["hour", "day"]   # FastAPI's own 422, loc ["query", "bucket"]
```

Same mechanism as `pagination.py`: the error goes through `_validation_error`, so the body is a
`ValidationProblemDetail` with `errors[].loc` naming the parameter, and the fixed `msg` never echoes
the submitted value. `Timestamp` is imported from `app.events.schemas` (moving it to a shared module
is not needed for this change).

Bucket count is checked in Python before any query, in the timeseries dependency:

```python
def bucket_count(window, bucket) -> int:
    first = _trunc(window.from_, bucket)
    last = _trunc(window.to - timedelta(microseconds=1), bucket)   # bucket holding the last instant
    return (last - first) // _STEP[bucket] + 1
# > MAX_BUCKETS -> _invalid("bucket", "The window has more than 744 buckets of this size.")
```

`_trunc` uses UTC (`replace(minute=0, second=0, microsecond=0)` / `(hour=0, ...)`), the same
alignment as SQL `date_trunc(unit, ts, 'UTC')`; a unit test pins both to the same bucket count.

### D3. Anchors and filter semantics

| Metric | Anchor (in `[from, to)`) | `endpoint_id` | `destination_id` |
|---|---|---|---|
| events | `events.received_at` | `events.endpoint_id = :e` | `EXISTS (SELECT 1 FROM deliveries d WHERE d.event_id = events.id AND d.destination_id = :d)` |
| deliveries | `deliveries.created_at` | `JOIN events ON events.id = deliveries.event_id` + `events.endpoint_id = :e` | `deliveries.destination_id = :d` |
| attempts | `delivery_attempts.started_at` | through `deliveries` → `events` | `deliveries.destination_id = :d` |

The joins are added only when a filter needs them. Deliveries are counted by their status at query
time (cohort view, decision 1). Retries = `attempt_number > 1` (a re-try of the same delivery; a
replay creates a new delivery whose attempts restart at 1).

### D4. Overview: one statement, three aggregate subqueries

```sql
SELECT ev.events_received,
       dl.total, dl.pending, dl.processing, dl.retry_scheduled,
       dl.succeeded, dl.dead_letter, dl.cancelled,
       at.total AS attempts_total, at.retries, at.sample_count, at.avg_ms, at.p95_ms
FROM
  (SELECT count(*) AS events_received
     FROM events e
    WHERE e.received_at >= :from AND e.received_at < :to
      /* AND e.endpoint_id = :e */ /* AND EXISTS (... :d) */) AS ev,
  (SELECT count(*) AS total,
          count(*) FILTER (WHERE d.status = 'pending')         AS pending,
          count(*) FILTER (WHERE d.status = 'processing')      AS processing,
          count(*) FILTER (WHERE d.status = 'retry_scheduled') AS retry_scheduled,
          count(*) FILTER (WHERE d.status = 'succeeded')       AS succeeded,
          count(*) FILTER (WHERE d.status = 'dead_letter')     AS dead_letter,
          count(*) FILTER (WHERE d.status = 'cancelled')       AS cancelled
     FROM deliveries d /* JOIN events e ON e.id = d.event_id */
    WHERE d.created_at >= :from AND d.created_at < :to /* filters */) AS dl,
  (SELECT count(*)                                                    AS total,
          count(*) FILTER (WHERE a.attempt_number > 1)                AS retries,
          count(a.duration_ms)                                        AS sample_count,
          avg(a.duration_ms)                                          AS avg_ms,
          percentile_cont(0.95) WITHIN GROUP (ORDER BY a.duration_ms) AS p95_ms
     FROM delivery_attempts a /* JOIN deliveries d ON d.id = a.delivery_id [JOIN events e ...] */
    WHERE a.started_at >= :from AND a.started_at < :to /* filters */) AS at;
```

Built with SQLAlchemy Core: `func.count().filter(Delivery.status == s)` generated from
`DeliveryStatus` (so a new enum value cannot be forgotten), `func.percentile_cont(0.95).within_group(
DeliveryAttempt.duration_ms)`. `avg`, `count(col)` and `percentile_cont` ignore `NULL`, which is
exactly "attempts that sent a request". The service only maps the single row to the model:
`success_rate = round(succeeded / (succeeded + dead_letter), 4)` or `None`; `avg`/`p95` rounded to 1
decimal or `None`.

### D5. Timeseries: series + two grouped subqueries, LEFT JOINed

```sql
WITH series AS (
  SELECT g AT TIME ZONE 'UTC' AS bucket_start                -- back to timestamptz
    FROM generate_series(
           date_trunc(:unit, CAST(:from AS timestamptz), 'UTC') AT TIME ZONE 'UTC',
           date_trunc(:unit, CAST(:to AS timestamptz) - interval '1 microsecond', 'UTC') AT TIME ZONE 'UTC',
           CAST(:step AS interval)) AS g                      -- '1 hour' | '1 day'
),
ev AS (
  SELECT date_trunc(:unit, e.received_at, 'UTC') AS b, count(*) AS n
    FROM events e
   WHERE e.received_at >= :from AND e.received_at < :to /* filters */
   GROUP BY 1
),
dl AS (
  SELECT date_trunc(:unit, d.created_at, 'UTC') AS b,
         count(*) AS total, count(*) FILTER (WHERE d.status = 'pending') AS pending, ...
    FROM deliveries d /* JOIN events e ... */
   WHERE d.created_at >= :from AND d.created_at < :to /* filters */
   GROUP BY 1
)
SELECT s.bucket_start, coalesce(ev.n, 0), coalesce(dl.total, 0), coalesce(dl.pending, 0), ...
  FROM series s
  LEFT JOIN ev ON ev.b = s.bucket_start
  LEFT JOIN dl ON dl.b = s.bucket_start
 ORDER BY s.bucket_start;
```

Why these details:
- `date_trunc(unit, ts, 'UTC')` (three-argument form, PostgreSQL 12+) truncates in UTC whatever the
  session `TimeZone` is.
- `generate_series` runs over `timestamp without time zone` in UTC wall time: stepping a
  `timestamptz` by `'1 day'` follows the session time zone's DST rules and could produce 23/25-hour
  days. The series is converted back to `timestamptz` for the join.
- The window filter (`>= :from AND < :to`) sits inside `ev`/`dl`, so partial first/last buckets
  count only in-window rows and bucket sums equal the overview totals.
- `unit` is passed from the validated `Literal` (`'hour'`/`'day'`), never from raw input.

The row count is bounded by `MAX_BUCKETS` (744); mapping rows to `TimeseriesBucket` is a plain
comprehension over at most 744 already-aggregated rows, not over events.

### D6. Response models (`app/stats/schemas.py`)

```python
class DeliveryStatusCounts(BaseModel):   # one required int per DeliveryStatus value
    pending: int; processing: int; retry_scheduled: int
    succeeded: int; dead_letter: int; cancelled: int

class DeliveryCounts(BaseModel):
    total: int
    by_status: DeliveryStatusCounts

class OverviewDeliveries(DeliveryCounts):
    success_rate: float | None

class LatencyStats(BaseModel):
    avg: float | None; p95: float | None; sample_count: int

class AttemptStats(BaseModel):
    total: int; retries: int; latency_ms: LatencyStats

class StatsOverview(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    from_: datetime = Field(alias="from"); to: datetime
    events_received: int
    deliveries: OverviewDeliveries
    attempts: AttemptStats

class TimeseriesBucket(BaseModel):
    start: datetime; events_received: int; deliveries: DeliveryCounts

class StatsTimeseries(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    from_: datetime = Field(alias="from"); to: datetime
    bucket: Literal["hour", "day"]
    buckets: list[TimeseriesBucket]
```

If `event-delivery-summary` (implemented first) already defines an equivalent per-status counts
model, reuse it instead of declaring a second one, so the frontend gets a single generated type. A
unit test asserts `DeliveryStatusCounts.model_fields` equals `{s.value for s in DeliveryStatus}`.

Example overview body:

```json
{"from": "2026-01-14T12:00:00Z", "to": "2026-01-15T12:00:00Z",
 "events_received": 3,
 "deliveries": {"total": 6, "success_rate": 0.75,
   "by_status": {"pending": 0, "processing": 0, "retry_scheduled": 1,
                 "succeeded": 3, "dead_letter": 1, "cancelled": 1}},
 "attempts": {"total": 9, "retries": 3,
   "latency_ms": {"avg": 182.4, "p95": 610.0, "sample_count": 8}}}
```

### D7. Index and migration

Evaluated against the queries above:

- `events` window: `ix_events_received_at_id` (a backward range scan works on a `DESC` btree);
  with `endpoint_id`: `ix_events_endpoint_id_received_at_id`; destination `EXISTS`:
  `ix_deliveries_event_id_created_at_id`. **Nothing to add.**
- `deliveries` window: `ix_deliveries_created_at_id`; with `destination_id`:
  `ix_deliveries_destination_id_created_at_id`; endpoint join by `events` primary key. Status
  needs a heap read, acceptable at this scale (a covering `INCLUDE (status)` index is not worth the
  write cost now). **Nothing to add.**
- `delivery_attempts` window on `started_at`: **no index** → sequential scan of the whole table.
  Add:

```python
# app/deliveries/models.py, DeliveryAttempt.__table_args__
Index("ix_delivery_attempts_started_at", started_at),
```

Migration `migrations/versions/<date>_<NNNN>_index_delivery_attempts_started_at.py`, revision
number = next after the head at implementation time (after `event-delivery-summary`'s migration, if
it adds one): `op.create_index("ix_delivery_attempts_started_at", "delivery_attempts",
["started_at"])` / `op.drop_index(...)`. Plain (not `CONCURRENTLY`): Alembic runs migrations in a
transaction and the table is small and bounded by retention. The join from attempts to deliveries
uses the deliveries primary key.

An `EXPLAIN (ANALYZE, BUFFERS)` of both statements on seeded data is part of the tasks to confirm the
plans use these indexes.

### D8. Transactions and failure behavior

Each request runs one `SELECT` on the request's `AsyncSession`. Under `READ COMMITTED` a single
statement sees one snapshot, so all numbers in one response are mutually consistent. Plain reads
take no row locks, so they never block the worker's `FOR UPDATE SKIP LOCKED` claim, and the worker
never blocks them. Nothing is written, so there is nothing to roll back. A database failure surfaces
as the generic `500` problem (existing handler); no special handling.

## Risks / Trade-offs

- [Cohort counts drift: a recent window's `by_status` changes as deliveries finish] → specified
  explicitly ("status at request time"); it is what a live dashboard expects.
- [Retention purges history; long windows look empty in the past] → specified; ranges are not
  rejected; decision 7 offers an additive `retention_days` later.
- [Worst case: 366-day window with `RETENTION_DAYS=0` (retention off) scans large tables] → bounded
  by `MAX_RANGE`, indexes on every anchor, single statement; a `statement_timeout` or caching is a
  possible future change if it ever matters.
- [Python and SQL bucket alignment could disagree] → both truncate in UTC; unit test on bucket count
  plus integration test that `len(buckets)` equals the Python count.
- [`CREATE INDEX` blocks attempt inserts briefly during the migration] → milliseconds on a
  retention-bounded table; run with the stack stopped as usual for migrations.
- [Destination filter rule for events (semi-join) may surprise] → stated in the spec table and in
  `docs/api.md`; decision 3.
- [Two models for per-status counts if `event-delivery-summary` defines its own] → task to reuse.
