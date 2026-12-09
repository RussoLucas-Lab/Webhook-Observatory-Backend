## Context

Two processes run from one image: `api` (Uvicorn, one process, FastAPI) and `worker`
(`python -m app.worker`, an asyncio loop that is **not** an HTTP server). PostgreSQL is the only
stateful dependency and is also the queue (ADR-0001). The deliveries are claimed with
`FOR UPDATE SKIP LOCKED` (ADR-0008), and leases are recovered by whichever worker polls next
(ADR-0009).

What each process knows:

| Fact | Known by |
|---|---|
| An ingest request and its result (`accepted`, `duplicate`, `404`, `413`, `401`, `500`) | API only, in memory, at the moment it happens |
| How long the ingest route took | API only |
| An attempt's outcome and duration | Worker only, at the moment it commits the result (also stored in `delivery_attempts`) |
| An expired lease being recovered | Whichever worker polls (also stored as an `abandoned` attempt) |
| How many deliveries are due or dead-lettered | The database, at any moment |

`add-structured-logging` already writes one record per ingest outcome and one per attempt
outcome. The metrics follow the same points in the code, so a counter and its log record can
never disagree about what happened.

Constraints: no new service (no Prometheus, Pushgateway or Redis container); secrets and payloads
never leave the process (docs/security.md); no transaction held open during anything slow; the
developer is learning, so the moving parts should stay visible.

## Goals / Non-Goals

**Goals:**

- The six metrics of `docs/observability.md`, each with a precise definition of what increments it.
- Two scrape targets: the API's `/metrics` behind the admin key, and the worker's metrics port on
  the internal network only.
- A scrape that keeps working when the database does not, and never blocks the worker.
- Tests that check counter deltas for each spec scenario, plus a sweep proving nothing sensitive
  reaches the output.

**Non-Goals:** see the proposal. In short: no Prometheus or Grafana container, no per-route HTTP
metrics, no multi-process aggregation, no per-endpoint or per-destination labels, no alerting.

## Decisions

### D1. Library: `prometheus-client`

`uv add prometheus-client`. It provides the metric types, a default registry with process and
runtime metrics, the text renderer (`generate_latest`) and a threaded HTTP server
(`start_http_server`) for the worker. It is the official Python client, and its counters,
histograms and gauges are thread-safe. That matters in the worker, where the asyncio loop
increments and the server thread reads.

Alternatives: writing the text format by hand (about 60 lines, but then histograms, escaping and
the HTTP server are ours to get right) or `aioprometheus` (async-first, much less used). See Open
Question 1.

### D2. Module layout and metric definitions

```
app/metrics/
  __init__.py
  definitions.py   # metric objects, label values, buckets: imported by API and worker
  service.py       # gauge query + rendering (API only)
  router.py        # GET /metrics (API only)
```

```python
# app/metrics/definitions.py (sketch)
from prometheus_client import Counter, Histogram

INGEST_RESULTS = ("accepted", "duplicate", "not_found", "too_large", "signature_rejected", "error")
ATTEMPT_OUTCOMES = ("success", "retryable_error", "permanent_error", "abandoned")  # AttemptOutcome values

EVENTS_RECEIVED = Counter(
    "webhook_events_received", "Ingest requests handled by the ingest route.", ["result"]
)  # the client appends `_total`
INGEST_DURATION = Histogram(
    "webhook_ingest_duration_seconds", "Time the ingest route took.",
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
)
DELIVERY_ATTEMPTS = Counter(
    "webhook_delivery_attempts", "Delivery attempts by recorded outcome.", ["outcome"]
)
DELIVERY_DURATION = Histogram(
    "webhook_delivery_duration_seconds", "Time the destination took to answer.",
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 20, 30),
)

# Create every series up front so that it is exported as 0 before its first increment.
for _r in INGEST_RESULTS:
    EVENTS_RECEIVED.labels(result=_r)
for _o in ATTEMPT_OUTCOMES:
    DELIVERY_ATTEMPTS.labels(outcome=_o)
```

**Why module level on the default registry:** `create_app()` runs many times in tests, and
registering the same name twice raises an error. Module objects are created once per process. Both
processes import the whole module, so the API's output also shows the delivery families at `0`, and
the worker's shows the ingest families at `0`. That is harmless and documented: each fact is
counted in exactly one process. The alternative (one registry per process role) costs more code
for no real gain at this size.

`ATTEMPT_OUTCOMES` is checked against `AttemptOutcome` in a unit test (every value except
`in_progress`), so a new outcome cannot silently go uncounted.

Delivery buckets stop at 30 s because the largest destination timeout is 30 s
(`app/config.py`, `sender.py`).

### D3. Counting ingest: next to the outcome log, once per request

`app/events/ingest.py` already decides one outcome per request and logs it. The metric wraps the
same decision with a tiny helper, so the "exactly once" rule is enforced in one place:

```python
# app/metrics/definitions.py (sketch)
@contextmanager
def observe_ingest() -> Iterator[IngestObservation]:
    obs = IngestObservation(result="error")   # anything that escapes unset is an error
    started = time.perf_counter()
    try:
        yield obs
    finally:
        EVENTS_RECEIVED.labels(result=obs.result).inc()
        INGEST_DURATION.observe(time.perf_counter() - started)
```

```python
# app/events/ingest.py (sketch)
async def ingest(token, request, session):
    with observe_ingest() as obs:
        endpoint_id = await service.lookup_active_endpoint(...)
        if endpoint_id is None:
            obs.result = "not_found"
            raise _not_found()
        ...
        if stored.duplicate:
            obs.result = "duplicate"
            return JSONResponse(...)
        logger.info("ingest.accepted", ...)
        obs.result = "accepted"          # after the commit, like the log record
        return IngestAccepted(...)
```

`below_ingest_url` uses the same helper with `not_found`. A `405` never reaches a route, so it is
never counted. That is intended: it matches the log, where `405` writes no outcome record.

**Why `finally` and a default of `error`:** a `500` from an unreadable secret sets `error`
explicitly. An unexpected exception (a bug, the database disappearing mid-request) leaves the
default, so it is still counted once. Without the `finally`, crashes would be exactly the requests
that vanish from the metrics.

**Timing:** from the first line of the route until the response is decided. Serialization and the
middleware stack are not included. That is "what our code costs", which is what the histogram is
for. Reading the body is included: a slow sender shows up here, and that is honest about where the
time went.

### D4. The `/metrics` route and its authentication

```python
# app/metrics/router.py (sketch)
router = APIRouter(tags=["metrics"])

@router.get(
    "/metrics",
    dependencies=[Depends(require_admin)],
    response_class=PlainTextResponse,
    responses={200: {"content": {"text/plain": {}}}, 401: {"model": ProblemDetail}},
)
async def metrics(request: Request) -> Response:
    body = await service.render(request.app.state.engine, request.app.state.settings)
    return Response(body, media_type=CONTENT_TYPE)
```

Mounted in `create_app` at the root, next to `health_router`. It uses the same `require_admin`
dependency as `/api/v1`, so the `401` is byte-identical (same body, same `WWW-Authenticate`) and the
key is compared in constant time.

**Why the admin key and not a public route:** in a real deployment the API port is the one exposed
to the internet (senders must reach `/ingest`). Unprotected metrics would tell anyone the traffic
volume, the rejection rate and the backlog. Prometheus supports
`authorization: {type: Bearer, credentials_file: …}` natively. The cost is that the admin key also
lives in Prometheus's config. A separate `METRICS_TOKEN` would limit that, but it adds a second
secret to manage (Open Question 2).

**Why `/metrics` and not `/api/v1/metrics`:** `/metrics` is Prometheus's default `metrics_path`,
and `/api/v1` is the versioned JSON API. The cost is that the protection is not inherited from the
parent router, so the `admin-auth` "every route is protected" test lists `/metrics` explicitly.
That is a regression guard against someone deleting the dependency (Open Question 6).

`CONTENT_TYPE` is the library's constant for text format `0.0.4`. Recent versions of
`prometheus-client` have more than one constant, so the one used is checked against the installed
version during apply, and the spec only requires `text/plain; version=…`.

### D5. Gauges: one read-only query per scrape, in the API

```sql
-- app/metrics/service.py
SELECT
  (SELECT count(*)
     FROM deliveries d
     JOIN destinations dst ON dst.id = d.destination_id AND dst.status = 'active'
    WHERE d.status IN ('pending', 'retry_scheduled')
      AND d.next_attempt_at <= now())                         AS due,
  (SELECT count(*) FROM deliveries WHERE status = 'dead_letter') AS dead_letter;
```

- **Same rule as the claim** (`app/worker/claim.py::_CLAIM`): "due" means "what a worker would
  take right now". Deliveries paused by a disabled destination are not due, so a paused
  destination does not look like a stuck worker. A comment in both places points to the other.
- **One statement, one snapshot:** both counts see the same moment.
- **No locks:** a plain `SELECT` takes no row locks under MVCC, so it never waits for, and never
  blocks, `FOR UPDATE SKIP LOCKED` in the worker or the `UPDATE`s of `finish`.
- **Indexes:** `due` uses the partial index `ix_deliveries_due`. `dead_letter` has no index and is
  a sequential scan over `deliveries`. That is fine at lab scale. If it ever matters, a partial
  index `WHERE status = 'dead_letter'` is a one-line migration (not added now, see Risks).

**Transaction boundaries:** the query runs on its own connection from the engine
(`async with engine.connect()`), in autocommit-style read: one statement, released right away,
not the request's `AsyncSession`. It is wrapped in `asyncio.timeout(HEALTH_DB_TIMEOUT_SECONDS)`,
the same pattern and setting as `/health` (`app/health/service.py`). No transaction is open while
the response is rendered or sent.

**Why the API and not the worker:** the gauge most worth alerting on is "due keeps growing". It
grows when the worker is dead. A worker-computed gauge would then freeze or disappear with it,
which is exactly when you need it (Open Question 5).

**Why per scrape and not on a timer:** a timer needs a background task in the API, a choice of
interval and a staleness rule. Scrape time is when someone asks. Prometheus scrapes every 15–60 s,
so the cost is one cheap query per scrape.

### D6. When the database fails, the gauges are left out

Gauges live in a **per-scrape** `CollectorRegistry`, not in the default one:

```python
# app/metrics/service.py (sketch)
async def render(engine, settings) -> bytes:
    body = generate_latest(REGISTRY)               # counters, histograms, process_*, python_*
    try:
        due, dead = await _queue_counts(engine, settings.health_db_timeout_seconds)
    except (SQLAlchemyError, OSError, TimeoutError) as exc:
        logger.warning("metrics.database_unavailable", extra={"error_type": type(exc).__name__})
        return body
    scrape = CollectorRegistry()
    Gauge("webhook_deliveries_due", "…", registry=scrape).set(due)
    Gauge("webhook_deliveries_dead_letter", "…", registry=scrape).set(dead)
    return body + generate_latest(scrape)
```

**Why leave the gauges out instead of serving the last value or `0`:** a stale value looks
healthy, and `0` looks like "queue empty". A missing series is what Prometheus calls "no data", and
an alert on `absent(webhook_deliveries_due)` catches it. Answering `200` keeps the counters
flowing. A `503` would turn "the DB blipped" into "the API target is down" and lose the ingest
counters for that scrape.

Concatenating two text exposition bodies is valid because the family names do not overlap.
`metrics.database_unavailable` uses only `error_type`, which is already in the fixed field set, so
`structured-logging` does not change.

### D7. Worker: counting committed outcomes

```python
# app/worker/__main__.py (sketch, inside _process after finish)
try:
    async with sessionmaker() as session:
        owned = await finish(session, job, result, decision)
except (SQLAlchemyError, OSError):
    logger.warning("worker.finish_failed")
    return
if owned:
    record_attempt(result)        # DELIVERY_ATTEMPTS[result.outcome] += 1; observe duration if sent
_log_result(result, decision, owned)
```

```python
# in run(), for each recovered lease (already logged as delivery.lease_expired)
DELIVERY_ATTEMPTS.labels(outcome="abandoned").inc()
```

**Why count only what was committed:** the metric then agrees with the `delivery_attempts` table
over the same period. Each attempt counts once, in one process:

| Path | Counted as | By |
|---|---|---|
| Result recorded (`owned`) | `success` / `retryable_error` / `permanent_error` | the worker that sent it |
| Lease lost before reporting | `abandoned` | the worker that recovered it |
| `send_failed` (our bug) or `finish_failed` | `abandoned`, once the lease expires | the worker that recovers it |

So nothing is counted twice and nothing is lost. The only delay is a lease period
(`LEASE_SECONDS`).

`record_attempt` observes `DELIVERY_DURATION` with `result.duration_ms / 1000` only when
`duration_ms is not None` (the existing convention for "a request was sent"). `abandoned` has no
duration.

`app/worker/claim.py` stays free of metrics: it returns `Batch.recovered`, and the loop already
iterates over it for the log record. The counter goes in the same loop.

### D8. Worker metrics server

```python
# app/worker/__main__.py (sketch, in run() before the loop)
server = None
if settings.worker_metrics_port:
    try:
        server, _thread = start_http_server(settings.worker_metrics_port, addr="0.0.0.0")  # noqa: S104
    except OSError as exc:
        logger.warning("worker.metrics_unavailable", extra={"error_type": type(exc).__name__})
...
finally:
    if server is not None:
        server.shutdown()
```

- **Threaded, from the library:** `start_http_server` serves from a daemon thread. The asyncio loop
  is untouched, and a slow scrape cannot delay a claim.
- **`0.0.0.0` inside the container** is required for Docker's port mapping to reach it. Ruff's
  `S104` (bind to all interfaces) is silenced on that line with a comment explaining why. The
  exposure is controlled by `compose.yaml`, which publishes `127.0.0.1:9100:9100` only.
- **No authentication:** `start_http_server` does not support Bearer tokens. This port is never
  meant to be public: senders never talk to the worker, and the output holds only counts with
  closed label sets (D2). `docs/security.md` records this, and it is ADR material (D10).
- **A busy port does not stop delivery:** metrics are secondary. The warning record makes the
  problem visible in the logs, and the target being down makes it visible in Prometheus.
- **Shut down on stop** (`server.shutdown()` in the existing `finally`), so tests that run `run()`
  several times in one process do not leak listening sockets.
- `worker.started` keeps its members. The port is not logged, to avoid adding a member to the fixed
  field set for no real gain.

### D9. Configuration and Compose

- `app/config.py`: `worker_metrics_port: int = Field(default=9100)` plus a validator for
  "`0` or `1024..65535`". Ports below 1024 are rejected because the container runs as non-root.
- `.env.example`: `WORKER_METRICS_PORT=9100` with a comment (`0` disables).
- `compose.yaml`, service `worker`: `ports: ["127.0.0.1:${WORKER_METRICS_HOST_PORT:-9100}:9100"]`,
  following the existing `DB_HOST_PORT` pattern. No Dockerfile change.

### D10. One new ADR

`docs/decisions/0013-metrics.md`: `prometheus-client`; one target per process instead of a
Pushgateway or a DB-backed counter table; gauges computed by the API from the database at scrape
time; the API target behind the admin key versus the worker target on the internal network with no
auth; the "no ids as labels" rule.

### D11. Tests

- **Deltas, not absolutes:** metrics are process-global and tests share the process. A small
  helper reads a sample before and after (`REGISTRY.get_sample_value(name, labels)`) and asserts
  the difference. No test resets the registry.
- **Ingest:** one integration test per row of the result table, plus `405` (no change) and the
  duration count.
- **Worker:** the existing helpers in `tests/integration/worker_helpers.py` with respx destinations
  (`200`, `503`, `400`, timeout, private address), the existing lease-recovery setup for
  `abandoned`, and the existing lease-lost setup for "not counted".
- **Gauges:** rows inserted directly into the test database (`pending` due, `retry_scheduled` not
  due, disabled destination, `dead_letter`), then a scrape.
- **Database down:** the same technique `test_health.py` uses for `503` (an engine pointed at an
  unreachable database, or a query that sleeps beyond a short timeout).
- **Worker server:** `run()` with a free port (bound to port 0 by the test to find one), a request
  with `httpx` to `127.0.0.1:<port>/metrics`, then `stop`; and a second test with the port held
  open by a socket to check `worker.metrics_unavailable` plus a successful delivery.
- **Sweep:** the "nothing sensitive" scenario with markers in the token, URL, auth header, body,
  header and query, checked against both bodies; and a parser test (`prometheus_client.parser`)
  that every `webhook_` sample's labels are in the allowed lists.

## Risks / Trade-offs

- **[Counters reset on restart]** Every `--reload` and container restart starts the API's counters
  from 0. → That is normal for Prometheus: `rate()` and `increase()` handle resets. It is
  documented in `docs/observability.md`.
- **[One target per process]** If Uvicorn ever runs with `--workers N`, or the worker is scaled to
  several replicas, each process has its own counters. → Prometheus sums across targets for the
  worker. For multi-process Uvicorn, `prometheus-client`'s multiprocess mode would be needed. That
  is out of scope and noted as a known limit.
- **[Both processes export every family]** The API shows `webhook_delivery_attempts_total` at `0`
  and the worker shows `webhook_events_received_total` at `0`. → Documented. Dashboards select by
  `job`. Splitting registries was judged not worth the code (D2).
- **[Sequential scan for `dead_letter`]** Each scrape counts dead letters without an index. →
  Negligible at lab scale. Possible future change: a partial index. Not done now to avoid a
  migration whose need is unproven.
- **[Admin key in Prometheus's config]** A second place holds the admin key. → Prometheus reads it
  from a file (`credentials_file`). A dedicated `METRICS_TOKEN` is Open Question 2's alternative.
- **[Unauthenticated worker port]** Anyone on the Docker network can read the worker's counts. →
  It holds only counts with closed labels, it is published to the host on `127.0.0.1` only, and no
  deployment exposes the worker publicly.
- **[Access-log noise]** Each scrape writes one access record. → Accepted for now. Filtering
  `/metrics` out of the access log is a possible future change.
- **[`abandoned` lags]** An attempt lost by a crash is counted `LEASE_SECONDS` later, by another
  poll. → Inherent to lease recovery and documented.
- **[Global registry in tests]** Tests could interfere through shared counters. → They only assert
  deltas, and the suite runs serially (no xdist).

## Migration Plan

No schema change and no data migration. To deploy: `uv add prometheus-client`, rebuild the image
(`docker compose up -d --build`), set `WORKER_METRICS_PORT` if the default does not suit you. To
roll back, revert the commit and rebuild. Nothing is stored, so nothing needs cleaning up.

## Open Questions

**Resolved 2026-12-09:** the developer approved the recommended option (A) for all seven questions.
Specs and tasks already assume those options, so no artifact changed. The options are kept below
as a record of what was considered.

1. **Which library?**
   - A. `prometheus-client` — **recommended**. It is the official client: it gives the text format,
     thread-safe metrics, process metrics and the worker's HTTP server for one dependency.
   - B. Write the text format by hand. No dependency and very instructive, but we own histogram
     math, escaping and a small HTTP server in the worker.
   - C. `aioprometheus`. Async-native, but much less used, and it would still need a server in the
     worker.
2. **How is the API's `/metrics` protected?**
   - A. The admin API key (`require_admin`) — **recommended**. One secret, a uniform `401`, and
     Prometheus supports Bearer natively.
   - B. A dedicated `METRICS_TOKEN` setting. Least privilege (a leaked Prometheus config cannot
     call the admin API), but a second secret to generate, validate and keep out of logs.
   - C. Public, relying on the network. Simplest, but in a real deployment the API port is
     internet-facing, so traffic and rejection rates would leak.
3. **How are worker-side metrics exposed?**
   - A. A metrics port on the worker (`start_http_server`), unauthenticated, published on
     `127.0.0.1` only — **recommended**. The standard model: one target per process, true
     counters and histograms.
   - B. No worker endpoint. The API derives attempt counts from `delivery_attempts` at scrape
     time. One target, but `add-retention` deletes rows (so the "counter" would go down), and a
     duration histogram from the table is expensive.
   - C. The worker writes its counters to a database table and the API serves them. One target,
     but it adds a write on every attempt and a table that exists only for metrics.
4. **What values does `result` take on `webhook_events_received_total`?**
   - A. `accepted`, `duplicate`, `not_found`, `too_large`, `signature_rejected`, `error` —
     **recommended**. Still bounded (six values), and it tells a misconfigured secret (`401`
     spike) apart from a token scanner (`404` spike), mirroring the log reasons.
   - B. The doc's `accepted`, `duplicate`, `rejected` (plus `error`). Fewer series. The reason is
     only in the logs.
   - C. B plus a second label `reason`. The same information as A, but with two labels where one
     would do.
5. **Where are the queue gauges computed?**
   - A. In the API, by one read-only query per scrape — **recommended**. They stay correct while
     the worker is down, which is when they matter.
   - B. In the worker, periodically. No query on the API path, but they freeze or vanish exactly
     when the worker stops.
   - C. Both. Redundant series with subtly different definitions.
6. **Which path?**
   - A. `/metrics` at the root with an explicit `require_admin` — **recommended**. Prometheus's
     default path, and a test lists it among the protected routes.
   - B. `/api/v1/metrics`. Protection is inherited from the router and `admin-auth` does not
     change, but a non-JSON, unversioned format sits inside the versioned JSON API, and every
     scrape config needs a custom `metrics_path`.
7. **What if the worker cannot open its metrics port?**
   - A. Log `worker.metrics_unavailable` (`WARNING`) and keep delivering — **recommended**.
     Delivering webhooks matters more than counting them.
   - B. Refuse to start (exit non-zero). It fails loudly, but a port clash stops all deliveries.
