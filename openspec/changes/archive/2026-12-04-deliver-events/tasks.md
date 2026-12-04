## 1. Kick-off

- [x] 1.1 Confirm the Open Questions in `design.md` with the developer (retryable failure reason, lease reclaim scope, worker concurrency model, event detail `deliveries`); update specs/design/tasks if any answer differs from the recommendation
- [x] 1.2 Mark `deliver-events` as 🟨 (in progress) in `docs/roadmap.md`
- [x] 1.3 Write `docs/decisions/0008-delivery-claim-and-lease.md` (design D10): two transactions around the HTTP call, `SKIP LOCKED` claim, lease length rule, `attempt_count` fencing, attempt row at claim; alternatives rejected

## 2. Configuration

- [x] 2.1 Add `worker_batch_size: int = Field(10, ge=1, le=100)` and `lease_seconds: int = Field(60, ge=45)` to `Settings` in `app/config.py`
- [x] 2.2 Remove `WORKER_CONCURRENCY` from `.env.example` and `docs/dev-environment.md` (if Open Question 3 = A); keep the retry settings listed for the next change
- [x] 2.3 Unit tests in `tests/unit/test_config.py`: worker defaults, invalid batch sizes (`0`, `101`, `ten`), lease too short (`30`), custom values; switch the "unknown variables are ignored" test away from `WORKER_BATCH_SIZE` (now a known setting) to another unknown name

## 3. Models and migration

- [x] 3.1 Create `app/deliveries/__init__.py` and `app/deliveries/models.py`: `DeliveryStatus` and `AttemptOutcome` (`StrEnum`, all values, `values_callable`), `Delivery` and `DeliveryAttempt` with columns, FKs (`ON DELETE CASCADE` from events/deliveries), CHECK constraints and indexes as in design D2; import in `migrations/env.py`
- [x] 3.2 Generate migration `0006` (`alembic revision --autogenerate -m "create deliveries"`), set revision `0006` / `down_revision = "0005"`; review by hand: both enum types, partial indexes (`ix_deliveries_due`, `uq_deliveries_event_id_destination_id`) with their `WHERE`, `DESC` columns, CHECKs; downgrade drops both tables then both types
- [x] 3.3 Apply with `alembic upgrade head`, then verify the `downgrade -1` / `upgrade head` round-trip
- [x] 3.4 Integration test: the CHECK constraints reject inconsistent rows (`processing` without lease, terminal without `completed_at`, `dead_letter` without reason, `in_progress` attempt with `finished_at`) and the partial unique index rejects a second non-replay delivery for the same (event, destination)

## 4. Ingest creates deliveries

- [x] 4.1 Extend `store_event` in `app/events/service.py`: after the endpoint `FOR SHARE` check and the event insert (flush), run the `INSERT … SELECT … FOR SHARE OF d` from design D1, then commit once
- [x] 4.2 Integration tests (`tests/integration/test_ingest_deliveries.py`): one delivery per active linked destination (disabled and unlinked excluded); no links → `202` and no deliveries; delivery fields (`pending`, `attempt_count` 0, `max_attempts` snapshot, `next_attempt_at` = `received_at`, `is_replay` false); max_attempts snapshot unchanged after destination PATCH; disabled-then-ingest and unlink-then-ingest create nothing and keep earlier deliveries; atomicity (force the delivery insert to fail → `5xx`, no event, no delivery); `202` body unchanged; ingest makes no outbound request (respx asserts zero calls)

## 5. Deliveries read API

- [x] 5.1 Create `app/deliveries/schemas.py`: `DeliveryRead`, `AttemptRead`, `AttemptList` (`items`), `DeliveryFilters` (`event_id`, `destination_id`, `status: DeliveryStatus | None`)
- [x] 5.2 Create `app/deliveries/service.py`: `list_page` (filters + keyset on `created_at`, `id`), `get`, `list_attempts` (`None` for unknown delivery, else ordered by `attempt_number`), `list_for_event` (oldest first)
- [x] 5.3 Create `app/deliveries/router.py` (`GET /deliveries`, `GET /deliveries/{delivery_id}`, `GET /deliveries/{delivery_id}/attempts`) and include it in `api_router` in `app/api.py`
- [x] 5.4 Add `deliveries: list[DeliveryRead]` to `EventDetail` and fill it in `app/events/service.get_detail` (if Open Question 4 = A)
- [x] 5.5 Integration tests (`tests/integration/test_deliveries_api.py`): representation keys exactly; get unknown `404` / malformed `422`; filters by event, destination+status; unknown filter id → empty; invalid `status` and malformed UUID filters `422` with the right `loc`; walking pages 2/2/1; attempts list shape, empty for `pending`, unknown `404`; auth value never in any body; unauthenticated `401` (the "every admin route is protected" test covers the new routes)
- [x] 5.6 Update `tests/integration/test_events.py` for the event detail `deliveries` member (with two deliveries, and `[]`)

## 6. Worker: result classification and request building (pure)

- [x] 6.1 Create `app/worker/results.py`: `AttemptResult` dataclass (outcome, http_status, error_code, error_message, excerpt, duration_ms), `classify_status(int)`, `classify_exception(Exception)`, fixed error messages per code, `delivery_outcome(result) -> (status, dead_letter_reason)` per design D5 (retryable → `retries_not_enabled` if Open Question 1 = B)
- [x] 6.2 Add `make_excerpt(bytes) -> str` (first 2048 bytes, UTF-8 `errors="replace"`, NUL → U+FFFD, ≤ 2048 chars)
- [x] 6.3 Unit tests `tests/unit/test_worker_results.py`: every row of the classification table (2xx, 3xx, 400/404/410/422, 408/425/429, 500/503, 1xx/≥600, each HTTPX exception type, `UrlRejected`, `InvalidToken`); delivery outcome and reason per outcome; excerpt cut at 2048, invalid UTF-8 and NUL replaced; error messages never contain a URL passed in the exception

## 7. Worker: sender

- [x] 7.1 Create `app/worker/sender.py`: `build_client(settings)` (`follow_redirects=False`, `trust_env=False`, connection limit = batch size); `build_headers(job, plaintext_auth)` (content type only if stored, user agent from package version, idempotency + `X-Webhook-Observatory-*` set after the auth header)
- [x] 7.2 Add `send(client, job, settings) -> AttemptResult`: `validate_destination_url` (→ `url_rejected`, no request), `decrypt_secret` (→ `auth_header_unreadable`, no request), `client.stream("POST", …)` with `httpx.Timeout(t, connect=min(5, t))` inside `asyncio.timeout(t)`, read at most 2048 bytes, monotonic duration; never lets an HTTPX exception text escape
- [x] 7.3 Unit tests `tests/unit/test_worker_sender.py` with respx: body bytes exact (JSON with odd spacing, binary, empty), headers (idempotency, event id, attempt, user agent, content type present/absent, auth header decrypted), sender headers not forwarded, redirect not followed (no call to the `Location` target), timeout (slow answer, dripping body) bounded by `timeout_ms`, 5 MB body cut, connect error, URL rejected with the resolver faked to a private IP (no request, message without host/IP), private allowed with the dev flag, unreadable ciphertext (no request), no proxy env used

## 8. Worker: claim and finish

- [x] 8.1 Create `app/worker/claim.py`: `claim_batch(session, batch_size, lease_seconds) -> list[Job]` running TX1 from design D3 (CTE `FOR UPDATE OF d SKIP LOCKED`, `UPDATE … RETURNING`, insert `in_progress` attempts, load send context, commit)
- [x] 8.2 Add `finish(session, job, result)` running TX2 (finish the attempt; guarded delivery `UPDATE … WHERE status = 'processing' AND attempt_count = :n`; returns whether the delivery was updated)
- [x] 8.3 Integration tests (`tests/integration/test_worker_claim.py`): claimed state before sending (processing, lease ≈ `LEASE_SECONDS`, `in_progress` attempt); held claim skipped not waited for (session A open, session B returns at once with the rest); 5 concurrent claimers over 50 deliveries → disjoint and complete, one attempt each; batch size and due-order respected; not-due, terminal and disabled-destination deliveries not claimed; re-enabled destination claimable again; stale finish (bump `attempt_count` before finish) leaves the delivery unchanged but finishes the attempt

## 9. Worker: loop and process wiring

- [x] 9.1 Rework `app/worker/__main__.py` per design D6: create engine/sessionmaker and HTTP client at startup, loop claim → `gather(process)` → wait only if the batch was not full; `process` = send + finish, never raises, logs per design D9; claim/finish failures logged (`worker.claim_failed`, `worker.finish_failed`) and survived; stop ends the loop after the in-flight batch; close client and engine on exit; keep `httpx`/`httpcore` loggers at `WARNING`
- [x] 9.2 Add `stop_grace_period: 45s` to the `worker` service in `compose.yaml`
- [x] 9.3 Integration tests (`tests/integration/test_worker_dispatch.py`, respx destinations, worker `run` driven in-process): end to end ingest → worker → `succeeded` with attempt recorded (`200` + excerpt, `204`); `400` and `302` → `dead_letter` `non_retryable_response`; `500` with `max_attempts` 5 → `dead_letter` `retries_not_enabled`, `attempt_count` 1, no further attempts on later iterations; `429` retryable; timeout; connection refused (message without URL); host now private → `destination_rejected`; unreadable auth header → `destination_rejected`; current URL used after PATCH; idle with no work; backlog of 5 with batch 2 drained without waiting the poll interval; stop during an in-flight attempt waits for it and claims nothing more; claim failure (sessionmaker raising) logged and the loop continues; `DEBUG` log capture contains no auth value, URL token or body marker
- [x] 9.4 Update `tests/unit/test_worker.py` for the new `run` signature (start log, programmatic stop within 1 s, invalid config exit code)

## 10. Docs and quality gates

- [x] 10.1 Update `docs/api.md` (deliveries section: filters, representation, attempts list not paginated, `422` for bad `status`; event detail `deliveries`; remove "arrives with `deliver-events`" notes)
- [x] 10.2 Update `docs/reliability.md` (claim SQL as implemented now and the parts added by `add-retries-and-dead-letter`; total attempt deadline; `LEASE_SECONDS ≥ 45`; `retries_not_enabled` until retries exist), `docs/domain.md` (`destination_rejected` widened; `retries_not_enabled` reason), `docs/data-model.md` (final CHECKs, indexes, lease index deferred, `error_message varchar(200)`), `docs/architecture.md` (worker modules `claim.py`, `sender.py`, `results.py`; batch concurrency; `stop_grace_period`), `docs/decisions/` index if any
- [x] 10.3 Run `docker compose run --rm api ruff check . --fix` and `ruff format .`; both clean
- [x] 10.4 Run full `docker compose run --rm api pytest`; all green
- [x] 10.5 Check `/docs`: the three delivery operations and the event detail show their models; no response model has a URL, auth value or request headers on attempts
- [x] 10.6 Demo check with Compose (`ALLOW_PRIVATE_DESTINATIONS=true`): link `http://httpbin:8080/status/200` and `http://httpbin:8080/status/500` to an endpoint, post a webhook, see one `succeeded` and one `dead_letter` delivery with attempts; `docker compose up -d --scale worker=3` and post 30 webhooks → each delivery has exactly one attempt
- [x] 10.7 Mark the change ✅ in `docs/roadmap.md` when archiving
