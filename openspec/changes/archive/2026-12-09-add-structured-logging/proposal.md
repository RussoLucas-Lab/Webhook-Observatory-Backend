## Why

Today both processes log plain text through `logging.basicConfig`: every value is glued into the
message (`delivery.retry_scheduled delivery_id=… attempt=…`), Uvicorn writes its own lines in a
second format, and nothing ties the lines of one HTTP request together. Answering "what happened to
this webhook?" means reading two formats and matching ids by eye. With V1 complete (capture,
delivery, retries, replay, signatures, deduplication), Phase 3 of `docs/roadmap.md` starts with
making the system operable, and `add-metrics` and any later tracing build on consistent log
fields.

Name and scope are taken as-is from `docs/roadmap.md`: "JSON logs, `request_id` middleware, worker
context binding, log events listed in observability.md". One deviation is called out rather than
decided silently: the event list in `docs/observability.md` and the events the code emits today do
not match (see Impact → Conflicts). The proposal reconciles them and asks the developer to confirm
the result (Open Questions 2 and 3 in `design.md`).

## What Changes

- **JSON lines on standard output.** Every log record of the `api` and `worker` processes is one
  line holding one JSON object. No more `key=value` text inside the message.
- **Fixed base fields on every record**: `timestamp` (UTC, ISO 8601 with milliseconds, `Z`),
  `level`, `service` (`api` or `worker`), `logger`, `message`.
- **`message` is a stable event name** (`ingest.accepted`, `delivery.retry_scheduled`, …) and the
  values travel as separate members (`endpoint_id`, `event_id`, `delivery_id`, `attempt_number`,
  `http_status`, `duration_ms`, `error_code`, `reason`, …). Only field names from a fixed set are
  ever written; anything else attached to a record is dropped.
- **Request correlation.** Every API response carries an `X-Request-ID` header. A valid
  client-supplied `X-Request-ID` (1–64 characters of letters, digits, `.`, `_`, `-`) is reused;
  anything else is ignored and a UUID is generated. The id is added to every log record written
  while that request is handled, including Uvicorn's access record and the unhandled-error record.
  When CORS is enabled the header is exposed to browsers, except on the `500` of an unhandled
  exception, which has no CORS headers at all (a limit that predates this change).
- **Worker context binding.** Every record written while the worker processes a delivery attempt
  carries `delivery_id`, `event_id` and `attempt_number` without each log call repeating them.
  Deliveries sent concurrently in one batch never see each other's context.
- **Uvicorn's own records use the same format.** Start-up, error and access records of the serving
  process go through the same JSON output, exactly once each. The existing redaction of ingest
  paths in the access log (`/ingest/[REDACTED]`, query string dropped) is preserved unchanged.
- **Log events are completed and renamed to one catalogue**:
  - new: `ingest.accepted`, `ingest.rejected` (`reason`: `not_found`, `too_large`),
    `delivery.claimed`;
  - kept, now with structured fields: `ingest.signature_rejected`,
    `ingest.signature_secret_unreadable`, `ingest.duplicate`, `ingest.event_id_unusable`,
    `delivery.succeeded`, `delivery.retry_scheduled`, `delivery.dead_lettered`,
    `delivery.lease_expired`, `delivery.lease_lost`, `delivery.send_failed`,
    `delivery.replay_created`, `destination.url_rejected`, `health.database_unavailable`,
    `worker.started`, `worker.stopping`, `worker.claim_failed`, `worker.finish_failed`;
  - renamed: `Unhandled error on <method> <route>` becomes `request.unhandled_error` with `method`
    and `route` members; the member `attempt` becomes `attempt_number`.
- **Security rules stay and become testable on the real output.** Ingest tokens, the admin API key,
  HMAC secrets and signature values, destination URLs and credentials, `Authorization` / `Cookie`
  headers, provider event ids and bodies never appear in a log line. The fixed field set is an extra
  guard: a field named `body` or `headers` cannot be written even by mistake.
- **No breaking change for API clients or senders.** Responses gain one header. **BREAKING for
  anyone parsing the current text logs** (nobody does: this is a local lab), and for tests that
  assert on `key=value` message text, which are updated in this change.
- **No migration, no new setting, no new dependency, no new service** (assuming the recommended
  options).

Ten decisions with real trade-offs are listed as Open Questions in `design.md`, each with options
and a recommendation — among them the logging library (stdlib `logging` + a small JSON formatter +
`contextvars`, versus adding `structlog`). Specs and tasks assume the recommended options; nothing
is implemented until the developer confirms them.

Non-goals (explicitly out of scope):

- Metrics (`add-metrics`), traces and OpenTelemetry (`add-opentelemetry`), log shipping, rotation,
  aggregation or any new container. Docker collects stdout; that is the whole pipeline.
- Storing the request id anywhere (on events, deliveries or attempts). A webhook is followed from
  ingest to the worker by `event_id` / `delivery_id`, which both sides already log.
- Sending a request id to destinations, or forwarding the sender's `X-Request-Id`. The stored
  event still keeps the sender's `x-request-id` header exactly as today.
- A `request_id` member in problem+json bodies (header only; Open Question 8).
- JSON output for the Alembic command line and for Uvicorn's `--reload` supervisor process, which
  never load the application.
- Changing log levels of existing events, sampling, rate-limiting of log lines, or an audit log
  (`add-audit-log` is a separate roadmap idea).
- Possible future changes noted, not done here: a human-readable `LOG_FORMAT=text` for local
  development; CORS headers on the `500` of an unhandled exception, so that a browser can read its
  `X-Request-ID`; an application-level access record (`http.request` with `route`, `http_status`,
  `duration_ms`) replacing Uvicorn's; `worker.heartbeat` (mentioned in `docs/observability.md` but
  not in the roadmap line); a non-blocking `QueueHandler`; trace context stored on the delivery.

## Capabilities

### New Capabilities
- `structured-logging`: the log output contract of both processes — one JSON object per line on
  stdout, the base fields, event names in `message` with values as members from a fixed field set,
  the level threshold, Uvicorn's records in the same format, how exceptions are written, and what
  never appears in a log line.
- `request-correlation`: the `X-Request-ID` contract of the API — generated or reused, validated,
  returned on every response, exposed through CORS, bound to every log record of the request and to
  nothing outside it.

### Modified Capabilities
- `event-capture`: new requirement — every ingest request handled by the ingest route writes exactly
  one outcome record (`ingest.accepted`, `ingest.rejected`, `ingest.signature_rejected`,
  `ingest.signature_secret_unreadable` or `ingest.duplicate`) with ids and a reason code only.
  Existing requirements are unchanged (the access log still shows `/ingest/[REDACTED]`).
- `delivery-dispatch`: new requirement — records written while an attempt is processed carry
  `delivery_id`, `event_id` and `attempt_number`; `delivery.claimed` and the outcome records with
  their members; context is isolated between concurrent deliveries. One existing requirement is
  modified by two words: "The worker never logs or stores secrets" said records identify work "by
  delivery id, attempt number and codes only"; the event id is added to that list.
- `admin-auth`: "Rejected credentials get a uniform 401" required identical headers; `X-Request-ID`
  is now stated as the one header whose value differs, because it identifies the request and never
  depends on which check failed. Nothing else about the `401` changes.

No requirement of `app-configuration` changes (`LOG_LEVEL` already exists with the same values),
nor of `worker-process` (`worker.started`, `worker.stopping`, `worker.claim_failed` and
`worker.finish_failed` keep their names), `error-responses` (the `500` body is unchanged; the
exception is still logged), `signature-verification` or `event-deduplication` (their "MAY be
logged with the endpoint id and a reason code" still describes the records).

## Impact

- Code:
  - new `app/log_context.py` (a `ContextVar` and `bind_context(...)`), `app/logging_config.py`
    (`JsonFormatter`, `configure_logging(settings, service)`), `app/request_id.py` (pure ASGI
    middleware);
  - `app/main.py` and `app/worker/__main__.py` (replace `logging.basicConfig`; add the middleware;
    bind the delivery context in `_process`; `delivery.claimed`);
  - `app/errors.py` (`request.unhandled_error`, `X-Request-ID` on the `500` response);
  - `app/events/ingest.py`, `app/events/service.py`, `app/deliveries/service.py`,
    `app/destinations/service.py`, `app/health/service.py` (log calls switch from formatted text to
    `extra=` members; two new ingest events);
  - `app/worker/claim.py`: `_RECOVER_EXPIRED` returns `d.event_id` too, so `delivery.lease_expired`
    can name the event (one more column in a `RETURNING`; no behaviour change);
  - `app/logging_filters.py`: the ingest redaction is unchanged; a second access-log filter hides
    the value of the `external_event_id` query parameter of the admin event filter.
- Database: none. No migration.
- API: one response header (`X-Request-ID`) on every route; `Access-Control-Expose-Headers` when
  CORS is enabled (not on an unhandled `500`, which has no CORS headers). No route, status code or
  body changes. OpenAPI is unaffected (the header is
  documented in `docs/api.md`).
- Infra: none. No new dependency (`uv.lock` unchanged), no new environment variable, no change to
  `compose.yaml` or the `Dockerfile`.
- Tests: new unit tests for the formatter, the context and the middleware; integration tests for
  the request id on every kind of response and in log records, for ingest and worker records, and a
  security sweep over the real JSON output. Existing tests that assert on message text
  (`"batch_size=10" in caplog.text`, `ingest.signature_rejected endpoint_id=… reason=mismatch`,
  `ingest.duplicate endpoint_id=… event_id=…`, `ingest.event_id_unusable …`, the unhandled-error
  message) are updated to assert on record members.
- Docs: `docs/roadmap.md` (🟨 now, ✅ on archive); `docs/observability.md` (final field table and
  event catalogue, how to read JSON logs in PowerShell, known limits, heartbeat sentence);
  `docs/security.md` § Logging (fixed field set, request id validation, exception text);
  `docs/api.md` (`X-Request-ID`); `docs/architecture.md` (code layout, middleware order);
  `docs/dev-environment.md` and `README.md` (reading logs); `docs/testing.md` (how log output is
  asserted). ADR-0001 to ADR-0011 are respected unchanged. **One new ADR is needed**:
  `docs/decisions/0012-structured-logging.md` (library choice, fixed field set, taking over
  Uvicorn's loggers, trust in client-supplied request ids).
- Conflicts found between docs, specs and code (resolved by this change, pending confirmation):
  - `docs/observability.md` lists `ingest.accepted`, `ingest.rejected`, `delivery.claimed` and
    `delivery.attempt.finished`; the code emits none of them. The code emits `delivery.succeeded`,
    `delivery.send_failed`, `delivery.replay_created`, `destination.url_rejected`,
    `health.database_unavailable`, `worker.claim_failed` and `worker.finish_failed`, which the doc
    does not list.
  - `docs/observability.md` § Health says the worker "logs a heartbeat every N polls"; no such
    record exists and no spec requires it.
  - `docs/observability.md` says logs go to stdout; `logging.basicConfig` writes to stderr.
  - The worker's `httpx` / `httpcore` loggers are capped at `WARNING` (they log URLs at `DEBUG`);
    the API process has no such cap. No spec is violated today because the API makes no HTTPX
    call, but the rule is made common to both processes.
  - No conflict between code and specs was found.
