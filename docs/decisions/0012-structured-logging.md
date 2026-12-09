# ADR-0012: Structured logging and request correlation

- **Status:** accepted
- **Date:** 2026-12-08
- **Related change:** `openspec/changes/archive/2026-12-09-add-structured-logging`

## Context

Both processes logged text with values glued into the message, Uvicorn added two more formats on two
streams, and nothing tied together the lines of one request. Logs have to be data, without adding
infrastructure, and without weakening the rule that secrets and payloads are never logged.

## Options considered

1. **stdlib `logging`, our own JSON formatter, `contextvars`** — no dependency, about a hundred
   lines; every third-party record already arrives through stdlib.
2. **`structlog`** — nicer call sites and ready-made binding, but a second logging API layered on
   stdlib, with both to configure.
3. **`python-json-logger`** — replaces only the formatter; the rest stays ours.

For Uvicorn: propagate its loggers into our handler (chosen), replace its access record with our own
(`--no-access-log`), or hand it a `--log-config` file.

## Decision

- Option 1. One JSON object per line on stdout, with `timestamp`, `level`, `service`, `logger` and
  `message`. For our code `message` is an event name and the values are members.
- Only a **fixed set** of member names is written; anything else attached to a record is dropped.
- One handler on the root logger. Uvicorn's loggers lose their handlers and their pinned `INFO`
  level and propagate into it, so `LOG_LEVEL` applies to them too. Its access record and the ingest
  redaction filter stay, and a second filter hides the `external_event_id` query value. `httpx`/`httpcore` are capped at `WARNING` in both processes.
- Context lives in one `ContextVar` holding a mapping that is replaced, never mutated. The API binds
  `request_id`; the worker binds `delivery_id`, `event_id`, `attempt_number` per attempt.
- A client's `X-Request-ID` is reused when it is one value of 1–64 `[A-Za-z0-9._-]`, otherwise a
  UUID is generated; never a reason to reject. Returned in a header only: not in bodies, not stored,
  not sent to destinations. The middleware is pure ASGI.
- The processes are correlated by `event_id` / `delivery_id`.
- A stack trace is written for an unhandled API error; the worker's send path and the health check
  write the exception's class name only.
- JSON is the only format.

## Consequences

- ➕ `docker compose logs` can be filtered by any id; a stack trace or hostile value cannot forge a
  second line.
- ➕ A careless `extra={"body": …}` writes nothing.
- ➖ A new member needs a line in `app/logging_config.py` and in `docs/observability.md`. The list
  checks names, not values: "ids and codes only" still needs review and tests.
- ➖ Raw output is harder to read in a terminal than text.
- ➖ Uvicorn's logger names and levels are assumed; tests against a real server would fail if a new
  version changed them.
- ➖ The `500` of an unhandled error is answered outside our middleware: its access record has no
  `request_id`, and with CORS it has no CORS headers, so a browser cannot read the id.
- ➖ Writing to stdout is blocking I/O on the event loop. A `QueueHandler` would fix it, but would
  have to capture the context when the record is created.
- Revisit with `add-opentelemetry` (trace context stored on the delivery).
