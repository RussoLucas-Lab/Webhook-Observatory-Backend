## Context

Both processes log, but only as text. This change turns the log into data: one JSON object per
line, the same fields everywhere, and ids that tie the lines of one request or one delivery attempt
together.

What exists today, checked against the code:

- `app/main.py::create_app` and `app/worker/__main__.py::main` call
  `logging.basicConfig(level=settings.log_level)`: the root logger gets one `StreamHandler` on
  **stderr** with the default text format. `basicConfig` does nothing when the root logger already
  has a handler, which is why `create_app` can be called many times in tests.
- Every log call formats its values into the message:
  `logger.info("delivery.retry_scheduled delivery_id=%s attempt=%s …", …)`. Seventeen events exist
  in `app/events/service.py`, `app/deliveries/service.py`, `app/destinations/service.py`,
  `app/health/service.py`, `app/errors.py` and `app/worker/__main__.py`. The names are already
  `noun.verb`; only the values are in the wrong place.
- `app/logging_filters.py::RedactIngestPath` is a `logging.Filter` installed on the `uvicorn.access`
  logger. It rewrites the third argument of Uvicorn's access record (the path with its query) to
  `/ingest/[REDACTED]`. It is covered by `tests/unit/test_logging_filters.py` and by integration
  tests that run a real Uvicorn server with `log_config=None`.
- Uvicorn configures its own logging before it imports the application: loggers `uvicorn`
  (handler on stderr, `propagate=False`), `uvicorn.error` (propagates to `uvicorn`) and
  `uvicorn.access` (handler on stdout, `propagate=False`). So the API container currently writes
  three formats on two streams.
- `app/worker/__main__.py` caps the `httpx` and `httpcore` loggers at `WARNING` because at `DEBUG`
  they log request URLs. `_process(job, …)` runs once per claimed delivery, all of a batch at once
  through `asyncio.gather`. `Job` has `delivery_id`, `event_id`, `attempt_number`; `Recovered` (an
  expired lease) has `delivery_id`, `attempt_number`, `status` but no `event_id`.
- `app/errors.py::_unhandled_error` logs `"Unhandled error on %s %s"` with the route template (not
  the path) and `exc_info`. `app/db.py` creates the engine with `hide_parameters=True`, so SQL
  errors do not carry bound values in their text.
- There is no request id anywhere, and no middleware besides the optional `CORSMiddleware`.
- `LOG_LEVEL` (`DEBUG`, `INFO`, `WARNING`, `ERROR`, default `INFO`) is already a validated setting.
- Many tests assert on logs through pytest's `caplog`: some on message text
  (`"batch_size=10" in caplog.text`, `ingest.signature_rejected endpoint_id=… reason=mismatch`),
  most as leak checks over `record.getMessage()` and `record.__dict__`.

Constraints: no new infrastructure and, unless the developer chooses otherwise, no new dependency;
config only through `app/config.py`; the security guardrails of `CLAUDE.md` §8 and
`docs/security.md` § Logging; ADR-0001 to ADR-0011 unchanged; never hold a transaction open while
waiting on someone else (logging must not change any transaction boundary).

## Goals / Non-Goals

**Goals:**
- One output contract for both processes: JSON lines on stdout with fixed base fields.
- Event names in `message`, values as members from a fixed set.
- A request id on every API response and on every log record of that request.
- Delivery context (`delivery_id`, `event_id`, `attempt_number`) on every worker record of an
  attempt, bound once.
- Uvicorn's records in the same format, with the existing ingest-path redaction intact.
- The event catalogue in `docs/observability.md` and the code say the same thing.
- Security rules verified against the real output, not only against `caplog` records.
- No migration, no new setting, no new service, no change to any response body or status.

**Non-Goals:**
- Metrics, traces, OpenTelemetry, log shipping or rotation.
- Storing or forwarding the request id; a `request_id` member in problem+json.
- JSON for the Alembic CLI and for Uvicorn's `--reload` supervisor process.
- A text format for local development, an application-level access record, a worker heartbeat, a
  non-blocking log handler. All noted as possible future changes in the proposal.

## Decisions

### D1. Library: stdlib `logging`, a small JSON formatter, `contextvars`

No new dependency. Three small pieces of our own:

| Module | What it holds |
|---|---|
| `app/log_context.py` | one `ContextVar` and `bind_context(**fields)` (a context manager) |
| `app/logging_config.py` | `JsonFormatter` and `configure_logging(settings, service)` |
| `app/request_id.py` | `RequestIdMiddleware` (pure ASGI) |

`app/logging_filters.py` keeps its ingest filter and gains a second one (D12). These are cross-cutting modules, so they live at the top
of `app/` next to `errors.py` and `pagination.py`, not in a feature folder.

Why not `structlog` (Open Question 1): it is a good library and its processor pipeline is exactly
this design, ready-made. But every third-party record (Uvicorn, SQLAlchemy, asyncio) still arrives
through stdlib `logging`, so `structlog` would be added *on top of* the stdlib configuration, not
instead of it: two APIs to learn and to keep consistent. The whole stdlib version is about a
hundred lines, and writing it teaches how `LogRecord`, handlers, formatters and propagation fit
together, which is the point of this project.

### D2. How a log call looks

```python
# before
logger.info("delivery.retry_scheduled delivery_id=%s attempt=%s error_code=%s delay_seconds=%.1f",
            job.delivery_id, job.attempt_number, result.error_code, decision.delay_seconds)

# after (delivery_id, event_id and attempt_number come from the bound context, D5)
logger.info("delivery.retry_scheduled",
            extra={"error_code": result.error_code, "http_status": result.http_status,
                   "delay_seconds": round(decision.delay_seconds, 1)})
```

`extra=` is the stdlib mechanism for attaching values to a record: each key becomes an attribute
of the `LogRecord`. Two things to know about it:

- A key that collides with a built-in record attribute (`message`, `name`, `args`, `module`, …)
  raises `KeyError`. None of our field names collides.
- pytest's `caplog.text` renders only the message, so tests that looked for `batch_size=10` in the
  text must look at the record attribute instead (D9).

### D3. The formatter and the fixed field set

```python
# app/logging_config.py (sketch)
CONTEXT_FIELDS = ("request_id", "endpoint_id", "event_id", "delivery_id", "attempt_number")
DETAIL_FIELDS = ("destination_id", "status", "http_status", "duration_ms", "error_code", "reason",
                 "error_type", "delay_seconds", "method", "route", "poll_interval_seconds",
                 "batch_size")

class JsonFormatter(logging.Formatter):
    def __init__(self, service: str) -> None: ...

    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "timestamp": _utc_iso_ms(record.created),   # 2026-01-15T12:30:00.123Z
            "level": record.levelname,
            "service": self._service,
            "logger": record.name,
            "message": record.getMessage(),
        }
        bound = current_context()                       # D4
        for name in (*CONTEXT_FIELDS, *DETAIL_FIELDS):
            value = getattr(record, name, None)
            if value is None:
                value = bound.get(name)
            if value is not None:
                entry[name] = value
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        return json.dumps(entry, default=str)
```

- **One line, always.** `json.dumps` escapes line breaks and quotes inside strings, so a stack
  trace or a hostile value cannot start a second, forged log line. This is the protection against
  log injection; the text format had none.
- **`default=str`** turns a `UUID` (or anything else that is not a JSON type) into its string form
  instead of raising inside a log call. A log call must never be the thing that fails a request.
- **A fixed field set (allowlist), not "every extra".** The formatter writes only the names above.
  Reason: the guardrail "never log payloads or secrets" should not depend on every future log call
  being careful. `extra={"body": …}` or `extra={"headers": …}` is simply not written. It also
  drops what third parties attach: Uvicorn puts a `color_message` attribute (with ANSI colour
  codes) on its records. The cost is that a new field needs a one-line change here and in
  `docs/observability.md` — which is the review moment we want. An allowlist of *names* does not
  inspect *values*: putting a token into `reason` would still leak, so the security tests (D9) and
  the rule "ids and codes only" remain necessary. (Open Question 7.)
- **Explicit beats bound.** A value passed in `extra=` wins over the bound context. This is what
  lets `delivery.lease_expired` name another delivery than the one in context (D5).
- **`service`** is passed by the entrypoint (`"api"` / `"worker"`), not read from the environment:
  it is a fact about which program is running, not configuration.
- **`timestamp`** is built from `record.created` (seconds since the epoch) in UTC with
  milliseconds. The stdlib default would use local time and a comma before the milliseconds.
- **`exception`** holds the text of `formatException` (type, message, stack). See D8 for when it is
  used and Open Question 10 for the trade-off.
- Third-party records (Uvicorn, SQLAlchemy, asyncio) go through the same formatter: their
  `message` is their formatted text. They are not "events" and are not renamed.

### D4. Context: one `ContextVar`, replaced, never mutated

```python
# app/log_context.py (sketch)
_context: ContextVar[Mapping[str, object]] = ContextVar("log_context", default=MappingProxyType({}))

def current_context() -> Mapping[str, object]:
    return _context.get()

@contextmanager
def bind_context(**fields: object) -> Iterator[None]:
    token = _context.set({**_context.get(), **fields})   # a new mapping every time
    try:
        yield
    finally:
        _context.reset(token)                             # back to what it was
```

Why this works, since it is the non-obvious part of the change:

- A `ContextVar` is like a thread-local for async code. A global variable would be shared by every
  request the event loop is juggling: request A sets its id, awaits the database, request B
  overwrites it, A resumes and logs B's id. A `ContextVar` holds one value **per context**.
- asyncio gives every **task** its own context: when a task is created (`asyncio.create_task`,
  `asyncio.gather`, or the server starting a task for a request) it gets a *copy* of the context of
  whoever created it. What the task sets afterwards is visible to the code it awaits, but not to
  its creator and not to sibling tasks. Plain `await`-ing a coroutine does **not** create a task:
  it runs in the caller's context. That is exactly the scoping we need: everything a request or a
  delivery calls sees its ids; nothing else does.
- The copy is shallow. If the variable held one mutable dict and code did
  `_context.get()["delivery_id"] = …`, every task would mutate the *same* dict and the isolation
  would be gone. Hence: always `set()` a new mapping, never mutate.
- `reset(token)` restores the previous value. Under Uvicorn each request is its own task, so a
  forgotten reset would die with the task; but tests call the app through `httpx.ASGITransport`
  inside the test's own task, where a value left behind would leak into the next request and into
  worker code run by the same test. So the reset is required, not cosmetic.
- The formatter reads the variable at the moment the record is formatted. The handler is a plain
  synchronous `StreamHandler`, so formatting happens inside the `logger.info(...)` call, in the
  context of the code that logged. (This would stop being true with a `QueueHandler`, which
  formats in another thread; a reason to keep that as a separate future change.)

### D5. Where context is bound

**API — request id** (D6): bound by the middleware for the whole request.

**API — ingest ids**: `app/events/ingest.py::ingest` passes `endpoint_id` and `event_id` in
`extra=` on its own records rather than binding them. There are only two or three records per
request and they are all emitted in that one function or in `store_event`, which already receives
the endpoint id.

**Worker — delivery context**:

```python
async def _process(job, sessionmaker, client, settings) -> None:
    with bind_context(delivery_id=job.delivery_id, event_id=job.event_id,
                      attempt_number=job.attempt_number):
        logger.info("delivery.claimed")
        ...  # send, decide, finish, log the outcome — unchanged
```

`run()` starts the batch with `asyncio.gather(*(_process(job, …) for job in jobs))`. `gather` wraps
each coroutine in its own task, each with its own copy of the context, so ten deliveries in flight
at once each see only their own ids, and the loop itself (which logs `worker.claim_failed`,
`worker.stopping`) sees none. Anything `_process` awaits — `sender.send`, the URL safety check,
`claim.finish` — inherits the binding without being passed anything.

**Worker — recovered leases**: `delivery.lease_expired` is logged by the loop for a delivery that
is *not* the one being processed, so its ids are passed explicitly in `extra=`. To include the
event id, the recovery statement returns one more column (no change to what it locks or updates):

```sql
-- app/worker/claim.py, _RECOVER_EXPIRED: last line only
RETURNING d.id, d.event_id, d.attempt_count, d.status   -- was: d.id, d.attempt_count, d.status
```

`Recovered` gains `event_id`. No other SQL changes; the claim statement and its `FOR UPDATE … SKIP
LOCKED` are untouched.

**Following one webhook through both processes**: the request id is not stored, so it ends with the
HTTP response. The bridge is the event id: `ingest.accepted` has `request_id` + `event_id`; every
worker record of that event's deliveries has `event_id` + `delivery_id`. For a replay,
`delivery.replay_created` has `request_id` + `event_id` + `delivery_id`. Storing a trace id on the
delivery is the job of `add-opentelemetry`.

### D6. The request id middleware

```python
# app/request_id.py (sketch)
HEADER = "X-Request-ID"
_VALID = re.compile(r"[A-Za-z0-9._-]{1,64}")

class RequestIdMiddleware:
    def __init__(self, app: ASGIApp) -> None: ...

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":                      # lifespan events pass straight through
            await self.app(scope, receive, send)
            return
        request_id = _usable(scope) or str(uuid.uuid4())
        scope.setdefault("state", {})["request_id"] = request_id   # read by the 500 handler

        async def send_with_id(message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)[HEADER] = request_id  # set, not append: exactly one
            await send(message)

        with bind_context(request_id=request_id):
            await self.app(scope, receive, send_with_id)
```

- **Pure ASGI, not `BaseHTTPMiddleware`** (`@app.middleware("http")`). The convenient class runs
  the rest of the application in a separate task and passes the response back through a stream. It
  works for a value set *before* the call, but it adds a task and a buffer to every request, and it
  interacts badly with streamed request bodies — and our ingest route reads the raw stream
  (`request.stream()`) on purpose, to enforce the size limit. A pure ASGI middleware is three
  functions wrapping each other and adds nothing in between.
- **How the id reaches the logs**: the middleware binds it; the route, its dependencies and the
  services run inside `await self.app(...)`, in the same task, so they see it (D4). Uvicorn writes
  its access record from inside `send(...)` when the response starts — still inside the `with` —
  so the access record gets the id too, for free.
- **Order**: `app.add_middleware` puts the last one added outermost. The request id middleware is
  added last, so it wraps CORS: preflight responses and CORS rejections also get an id.
  `CORSMiddleware` gains `expose_headers=["X-Request-ID"]`; without it a browser hides the header
  from the frontend's JavaScript. (`allow_headers=["*"]` already lets the browser send one.)
- **The `500` path is special.** Starlette builds the stack as `ServerErrorMiddleware` → *user
  middleware* → `ExceptionMiddleware` → router. Handled errors (`HTTPException`, validation) are
  turned into responses *inside* our middleware and pass through `send_with_id`. An unhandled
  exception is not: it travels up through our `with` (which resets the context) to
  `ServerErrorMiddleware`, and only there does `_unhandled_error` run and send the `500`. So
  `app/errors.py::_unhandled_error` reads the id back from `request.state.request_id` (the same
  `scope` dict the middleware wrote to), binds it around its `logger.error(...)`, and sets the
  header on its response itself. Known gap: Uvicorn's access record for that `500` is written
  outside the binding and has no `request_id`; the `request.unhandled_error` record of the same
  request has it.
- **CORS and the `500` path** (found during apply). The same layering means `CORSMiddleware` never
  sees that response: it has no CORS header at all, so a browser cannot read its `X-Request-ID`.
  This predates the change; the `request-correlation` spec states it as an exception. Fixing it is
  a possible future change.
- **Validation of the client's value**: exactly one header, 1–64 characters, `[A-Za-z0-9._-]`.
  UUIDs, ULIDs and `req_42`-style ids pass. Anything else is ignored and replaced, never rejected:
  a webhook must not get a `400` because of a tracing header. The value is echoed in a response
  header and written into every log line, so it is bounded and has a closed alphabet; JSON escaping
  (D3) would make any value safe to *log*, but a 4 kB "id" on every line is still abuse. (Open
  Question 5 is whether to accept client values at all on the public ingest route.)
- **Not stored, not forwarded.** The sender's `x-request-id` is still stored with the event's
  headers like any other header, and the worker still forwards no sender headers.

### D7. Configuration and Uvicorn's loggers

```python
def configure_logging(settings: Settings, service: str) -> None:
    root = logging.getLogger()
    root.setLevel(settings.log_level)
    for handler in [h for h in root.handlers if getattr(h, "_app_handler", False)]:
        root.removeHandler(handler)                       # ours only: see D9
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter(service))
    handler._app_handler = True
    root.addHandler(handler)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.handlers.clear()
        uvicorn_logger.propagate = True
        uvicorn_logger.setLevel(logging.NOTSET)           # inherit LOG_LEVEL
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    install_access_log_redaction()
```

Called from `create_app` (`service="api"`) and from the worker's `main` (`service="worker"`),
replacing both `logging.basicConfig` calls.

- **How logging routes a record**: a logger hands the record to its own handlers and then, if
  `propagate` is true, to its parent's, up to the root. Uvicorn gives its loggers their own
  handlers and switches propagation off. We do the opposite: remove their handlers and let the
  records travel to the root, where our single JSON handler writes them. One handler means one
  format, one stream, and each record exactly once.
- **Their levels are reset too** (found during apply). Uvicorn's default configuration pins its
  loggers to `INFO`, and a record propagating from a child is not checked against the parent
  logger's level, so without the reset `LOG_LEVEL=WARNING` would not silence access records.
- **Why this works at start-up**: `uvicorn app.main:app` configures its logging first and imports
  the application second. `create_app` therefore runs *after* Uvicorn's configuration and
  overrides it. Uvicorn's "Started server process" and "Application startup complete" records come
  later still, so they are JSON. No `--log-config` flag is needed, so `compose.yaml` and the
  `Dockerfile` stay as they are.
- **The redaction filter keeps working.** It is attached to the `uvicorn.access` *logger*. A
  logger's filters run when a record is logged *to that logger*, before any handler and before
  propagation, so the path is already rewritten when the record reaches the root handler.
- **stdout, not stderr**: one stream, as `docs/observability.md` says. `PYTHONUNBUFFERED=1` is
  already set in the image, so lines appear at once.
- **`httpx` / `httpcore` capped at `WARNING` in both processes.** The cap moves from `worker.run`
  into `configure_logging`. The existing `restore_http_log_levels` fixture keeps undoing it between
  tests.
- **What stays plain text**: the message printed when settings cannot be loaded (there is no valid
  `LOG_LEVEL` to configure with; the worker prints the `ConfigError` to stderr and exits `1`, as
  the `worker-process` spec requires); the few lines of Uvicorn's `--reload` supervisor process in
  local Compose (it never imports the application; the runtime image has no `--reload`); and the
  Alembic CLI, which configures logging from `alembic.ini`.
- **No new setting.** `LOG_LEVEL` already exists. A `LOG_FORMAT` switch is Open Question 6.

### D8. The event catalogue

Every application record after this change. "ctx" = from the bound context.

| `message` | Level | Where | Members |
|---|---|---|---|
| `ingest.accepted` (new) | INFO | `events/ingest.py`, after the commit | `request_id` ctx, `endpoint_id`, `event_id` |
| `ingest.rejected` (new) | INFO | `events/ingest.py` | `request_id` ctx, `reason` (`not_found`, `too_large`), `endpoint_id` only for `too_large` |
| `ingest.signature_rejected` | INFO | `events/service.py` | `request_id` ctx, `endpoint_id`, `reason` |
| `ingest.signature_secret_unreadable` | ERROR | `events/service.py` | `request_id` ctx, `endpoint_id` |
| `ingest.duplicate` | INFO | `events/service.py` | `request_id` ctx, `endpoint_id`, `event_id` (stored) |
| `ingest.event_id_unusable` | INFO | `events/service.py` | `request_id` ctx, `endpoint_id`, `reason` |
| `delivery.replay_created` | INFO | `deliveries/service.py` | `request_id` ctx, `delivery_id`, `event_id`, `destination_id` |
| `destination.url_rejected` | INFO | `destinations/service.py` | `request_id` ctx, `reason` |
| `health.database_unavailable` | WARNING | `health/service.py` | `request_id` ctx, `error_type` |
| `request.unhandled_error` (renamed) | ERROR | `errors.py` | `request_id`, `method`, `route`, `exception` |
| `worker.started` | INFO | `worker/__main__.py` | `poll_interval_seconds`, `batch_size` |
| `worker.stopping` | INFO | `worker/__main__.py` | — |
| `worker.claim_failed` | WARNING | `worker/__main__.py` | — |
| `delivery.claimed` (new) | INFO | `worker/__main__.py` | delivery ctx |
| `delivery.succeeded` | INFO | `worker/__main__.py` | delivery ctx, `http_status`, `duration_ms` |
| `delivery.retry_scheduled` | INFO | `worker/__main__.py` | delivery ctx, `error_code`, `http_status`, `delay_seconds` |
| `delivery.dead_lettered` | INFO | `worker/__main__.py` | delivery ctx, `reason`, `error_code`, `http_status` |
| `delivery.lease_lost` | WARNING | `worker/__main__.py` | delivery ctx |
| `delivery.send_failed` | ERROR | `worker/__main__.py` | delivery ctx, `error_type` |
| `worker.finish_failed` | WARNING | `worker/__main__.py` | delivery ctx |
| `delivery.lease_expired` | WARNING | `worker/__main__.py` | `delivery_id`, `event_id`, `attempt_number`, `status` (explicit) |

- **Reconciling with `docs/observability.md`** (Open Questions 2 and 3). The doc lists
  `delivery.attempt.finished`; the code has one record per attempt named after its outcome
  (`delivery.succeeded` / `retry_scheduled` / `dead_lettered`). The recommendation keeps the code's
  three names — one line per attempt, already used by tests — and removes
  `delivery.attempt.finished` from the doc. The doc's `ingest.accepted`, `ingest.rejected` and
  `delivery.claimed` do not exist and are added. `delivery.claimed` earns its place: when an
  attempt hangs or the worker dies, it is the only record that says the attempt started.
- **`ingest.rejected reason=not_found` has no `endpoint_id`**, for all three cases (unknown,
  disabled, revoked). `lookup_active_endpoint` returns nothing for a disabled or revoked endpoint,
  and changing that query only to enrich a log line is not worth it. A scanner hitting random
  tokens produces one such line per request; that is one more line next to the access record that
  already exists.
- **Levels are unchanged** for every existing event.
- **Exceptions.** `request.unhandled_error` keeps the stack trace (it exists today, and it is how a
  bug is found). The worker's `delivery.send_failed` keeps logging only the exception's class name
  (`error_type`), as today: that code path handles destination data, and the existing comment says
  the text "could hold anything". `health.database_unavailable` likewise keeps the class name only
  (driver messages contain host and user). (Open Question 10.)
- `attempt` is renamed `attempt_number`, the name the database and the API already use.

### D9. Tests and pytest's log capture

- **`configure_logging` must not break `caplog`.** pytest's capture is a handler on the root
  logger. `create_app` runs inside fixtures, i.e. while that handler is attached. If
  `configure_logging` replaced *all* root handlers, capture would silently stop. So it removes only
  handlers it created itself (marked with an attribute) and is safe to call repeatedly.
- **A fixture for the real output**: `log_lines` attaches a `StreamHandler` with a `JsonFormatter`
  on an in-memory buffer to the root logger and yields a function returning the parsed objects.
  Spec scenarios about "written lines" use it, so they test what an operator would actually read —
  including that the context reached the formatter. `caplog` remains fine for existing leak checks,
  which inspect `record.__dict__` and so also cover `extra=` values.
- **Existing assertions on message text change** (the values moved): `test_worker.py`
  (`batch_size=10`), `test_ingest_signatures.py`, `test_ingest_dedup.py`, `test_errors.py`. They
  assert on `record.getMessage() == "<event>"` plus record attributes, or use `log_lines`.
  Assertions of the form `"delivery.succeeded" in caplog.text` keep passing unchanged.
- **Unit tests without a server**: the formatter (fixed `LogRecord` in, parsed JSON out), the
  context (two `asyncio` tasks binding different values and logging concurrently), the middleware
  (a tiny ASGI app, driven with `httpx.ASGITransport`).
- **The security sweep** runs the three flows of the `structured-logging` spec with `LOG_LEVEL`
  `DEBUG` and searches the *written lines* for every secret marker, then checks that every member
  name of the application's records is in the fixed set.

### D10. Transaction boundaries and failure behaviour

- **No transaction boundary moves.** Logging touches no database and awaits nothing. The two
  ingest transactions, the worker's claim transaction and its finish transaction are exactly as
  they are; no log call is added between a statement and its commit that could delay it
  meaningfully.
- **A record never claims more than the database holds.** `ingest.accepted` is written after
  `store_event` returned, i.e. after the commit; if the commit fails the request ends in
  `request.unhandled_error` and no "accepted" line exists. `delivery.claimed` is written after the
  claim transaction committed (jobs are only returned after it). Outcome records are written after
  `finish` committed; if it fails, the record is `worker.finish_failed` instead. `ingest.duplicate`
  and the rejections describe requests that wrote nothing.
- **The reverse can happen**: the process can die between a commit and its log line. The database
  is the source of truth; logs are a best-effort narrative. Nothing reads logs to make a decision.
- **A log call cannot fail the work.** The formatter never raises on a value (`default=str`), and
  stdlib `logging` swallows exceptions raised inside a handler (`logging.raiseExceptions` only
  prints them). A full disk or closed stdout degrades logging, not ingest or delivery.
- **Blocking I/O**: `StreamHandler` writes synchronously. Writing a line to a pipe that Docker
  drains is microseconds, but it is blocking I/O on the event loop; if the reader stalled, the
  loop would stall with it. Acceptable for this project and unchanged from today; a `QueueHandler`
  is the known fix and is listed as a future change (it would also need the context captured at
  record creation, see D4).
- **Unhandled errors are logged twice**, as today: once by our handler (`request.unhandled_error`)
  and once by Uvicorn (`Exception in ASGI application`, on `uvicorn.error`), because Starlette
  re-raises after sending the `500`. Both are now JSON. Kept: suppressing Uvicorn's would hide
  errors raised outside our handler.

### D11. One new ADR

`docs/decisions/0012-structured-logging.md`: stdlib + own formatter over `structlog`; event name in
`message` and a fixed field set; one root handler with Uvicorn's loggers propagating into it;
request id generated or reused under validation, returned in a header, not stored; correlation
between processes by `event_id` / `delivery_id`. Written during apply, reflecting the answers to
the Open Questions.

### D12. Provider event ids in the access log (found during apply)

`GET /api/v1/events?external_event_id=…` put the provider's event id in Uvicorn's access record,
which the "never contain" requirement forbids. A second filter on `uvicorn.access`,
`RedactSensitiveQuery`, replaces the value with `[REDACTED]`. It decodes parameter names before
comparing (`external%5Fevent_id` is the same parameter to the application), ignores case, handles
each repetition and applies to every path (a trailing-slash redirect carries the same query). Other
parameters are left as sent, so `limit` and `cursor` stay useful for debugging. Rejected: dropping
every query string (loses that), and narrowing the spec to ingest traffic. A new sensitive query
parameter must be added to the filter's list.

## Risks / Trade-offs

- [JSON is harder to read in a terminal than text] → `docs/dev-environment.md` gets PowerShell
  one-liners (`docker compose logs --no-log-prefix api worker | Where-Object { $_ -like '{*' } |
  ForEach-Object { $_ | ConvertFrom-Json } | Format-Table timestamp, level, message, event_id`). A
  `LOG_FORMAT=text` switch is Open Question 6.
- [A new field is silently dropped if nobody adds it to the fixed set] → the unit test "every
  `extra=` key used in `app/` is in the field set" (a grep-style test over the catalogue) and the
  spec scenario "every member name is from the fixed set"; the drop is the safe direction.
- [An allowlist of names does not inspect values] → the security sweep over the written lines; the
  rule "ids and codes only" in `docs/security.md`.
- [Stack traces can carry exception messages built from data] → `hide_parameters=True` already
  keeps SQL values out; the worker path logs the class name only; route templates, not paths, are
  logged. Residual risk is the same as today (Open Question 10).
- [Clearing Uvicorn's handlers depends on import order and on Uvicorn's logger names] → covered by
  an integration test against a real Uvicorn server with its default `log_config`; if a future
  Uvicorn renamed its loggers the test fails rather than the format silently splitting.
- [A browser cannot read the `X-Request-ID` of an unhandled `500`: no CORS headers there] → stated
  in the spec and `docs/api.md`; the log record has the id; fix noted as a possible future change.
- [A unique `X-Request-ID` makes two `401` responses differ] → the `admin-auth` delta names it as
  the one exception to "identical headers"; the value never depends on which check failed.
- [The access record of an unhandled `500` has no `request_id`] → documented; the
  `request.unhandled_error` record has it and the response header has it.
- [A client can choose its request id, including one that collides with another request's] →
  ids are for correlation, not for authorisation or uniqueness; nothing keys on them.
- [`ingest.accepted` roughly doubles the API's log lines per webhook (access record + outcome)] →
  both are small; `LOG_LEVEL=WARNING` removes both.
- [Many existing tests assert on log text] → they are updated in dedicated tasks before the
  call sites change, so the suite is green at the end of every task group.

## Migration Plan

No schema change and no data migration. Deploy is a restart of `api` and `worker`; rollback is the
previous image. During a rolling restart old text lines and new JSON lines can interleave in
`docker compose logs`; harmless. Nothing persists the format, so there is nothing to convert.

## Open Questions

**Resolved 2026-12-08:** the developer approved the recommended option (A) for all ten questions.
Specs and tasks already assume those options, so no artifact changed. The options are kept below
as a record of what was considered.

1. **Which logging library?**
   - A. stdlib `logging` + our own `JsonFormatter` + `contextvars` — **recommended**. No new
     dependency, about a hundred lines, and it shows how logging actually works. Third-party
     records already come through stdlib, so there is one system.
   - B. `structlog` (new dependency, `uv add structlog`). Nicer call sites
     (`log.info("delivery.claimed", delivery_id=…)`), built-in `contextvars` binding and JSON
     renderer, good console output for development. Cost: a second logging API layered on stdlib,
     configuration for both, and the field allowlist becomes a custom processor anyway.
   - C. `python-json-logger` (new dependency). Only replaces the ~40-line formatter; context,
     allowlist and Uvicorn handling stay ours. Least gain per dependency.
2. **How are delivery attempts named?**
   - A. One record per attempt, named after the outcome: `delivery.succeeded`,
     `delivery.retry_scheduled`, `delivery.dead_lettered` (today's code); drop
     `delivery.attempt.finished` from `docs/observability.md` — **recommended**. One line per
     attempt, no rename of existing events or tests.
   - B. The doc's scheme: `delivery.attempt.finished` for every attempt (with `status`,
     `http_status`, `duration_ms`, `error_code`), plus `delivery.retry_scheduled` /
     `delivery.dead_lettered` as state-change records; `delivery.succeeded` removed. One query
     ("all finished attempts") is simpler; failed attempts produce two lines.
   - C. B but keeping `delivery.succeeded` too. Most lines, no clear gain.
3. **Which new events are added, and at which level?**
   - A. `ingest.accepted`, `ingest.rejected` (`not_found`, `too_large`) and `delivery.claimed`, all
     at `INFO` — **recommended**. It is the list in `docs/observability.md`; every ingest request
     and every attempt then has a start and an outcome in the log.
   - B. Same events, but `delivery.claimed` and `ingest.rejected reason=not_found` at `DEBUG`.
     Quieter at the default level (scanners, busy workers); a hung attempt is then invisible unless
     `LOG_LEVEL=DEBUG`.
   - C. Add nothing: only restructure the events that exist, and trim the doc. Smallest; an
     accepted webhook is then visible only as an access record without ids.
4. **What happens to Uvicorn's own log lines?**
   - A. Remove Uvicorn's handlers and let its loggers propagate to our JSON handler; keep its
     access record (message text as today, plus `request_id`) and the existing redaction filter —
     **recommended**. Smallest change, no Compose or Dockerfile change, the `event-capture`
     requirement about the access log stays as written.
   - B. Start Uvicorn with `--no-access-log` and write our own access record from the middleware
     (`http.request` with `method`, `route`, `http_status`, `duration_ms`). Better data (route
     template instead of path, duration, real fields) and no token can ever reach it. Cost: the
     `event-capture` requirement that mentions the access log must be modified, the command changes
     in `compose.yaml` and the `Dockerfile`, and the redaction filter becomes dead code to remove.
     A good follow-up change.
   - C. A `--log-config` file handed to Uvicorn. Logging is then configured in two places (file
     for Uvicorn, code for the worker) that must agree.
5. **Is a client-supplied `X-Request-ID` trusted?**
   - A. Reuse it everywhere when it is 1–64 characters of `[A-Za-z0-9._-]`, otherwise generate —
     **recommended**. Matches `docs/observability.md`; lets the frontend and `curl` demos pick an
     id and find it in the logs.
   - B. Always generate; ignore the client's header. Nothing chosen by a stranger enters the log,
     and ids are always unique; the caller learns the id only from the response.
   - C. Reuse it on `/api/v1` (authenticated callers) and always generate on `/ingest` and
     `/health`. Tighter, at the price of a path-dependent rule.
6. **Is JSON the only output format?**
   - A. JSON always — **recommended**. One format to test and document; PowerShell one-liners in
     the docs make it readable.
   - B. A `LOG_FORMAT` setting (`json` default, `text` for local development) rendering
     `timestamp level message key=value …`. Friendlier `docker compose logs`; costs a setting, a
     second formatter, an `app-configuration` requirement change and tests for both.
7. **Which members may a record carry?**
   - A. A fixed set of names; anything else is dropped — **recommended**. A payload or header
     cannot be logged by a careless `extra=`; adding a field is a visible one-line change.
   - B. Every `extra=` key is written. Zero friction for new fields; the guardrail then rests only
     on review and on the security tests.
   - C. Fixed set at the top level, everything else under a nested `extra` object. Nothing is
     lost, and nothing is protected either.
8. **Does the request id also appear in problem+json bodies?**
   - A. Header only — **recommended**. No change to the `error-responses` contract or to the
     frontend's error model; the id is one header read away.
   - B. Add a `request_id` extension member to every problem+json (RFC 9457 allows extension
     members). Convenient to show in a UI error message; modifies `error-responses` and every
     exact-keys test, and breaks the byte-identical `404` / `401` bodies that three specs require.
9. **The worker heartbeat that `docs/observability.md` mentions?**
   - A. Not in this change; correct the sentence in the doc and list `worker.heartbeat` as a
     possible future change — **recommended**. It is not in the roadmap line, and deciding its
     period and content is its own small design.
   - B. Add `worker.heartbeat` now (every N polls, with counts of claimed deliveries since the last
     one). Useful liveness signal; needs a setting and a `worker-process` requirement.
10. **How much of an exception is written?**
    - A. As today: full stack trace for an unhandled API error (`exception` member), class name
      only (`error_type`) in the worker's send path and the health check — **recommended**. Bugs
      stay debuggable; the paths that handle destination or driver data stay tight.
    - B. Class name only everywhere, no stack trace. Safest against a secret inside an exception
      message; finding an API bug then needs a reproduction.
    - C. Stack trace everywhere, including the worker's send path. Best for debugging the worker;
      contradicts the existing rule that HTTPX exception text (which contains the URL) is never
      logged.
