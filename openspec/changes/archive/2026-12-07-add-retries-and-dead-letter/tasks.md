## 1. Kick-off

- [x] 1.1 Confirm the seven Open Questions in `design.md` with the developer (lease recovery mechanism, late result of an abandoned attempt, jitter strategy, `Retry-After` scope and cap, cancel while `processing`, cancel twice, unresolvable host); update specs/design/tasks if any answer differs from the recommendation
- [x] 1.2 Mark `add-retries-and-dead-letter` as 🟨 (in progress) in `docs/roadmap.md`
- [x] 1.3 Write `docs/decisions/0009-retry-scheduling-and-lease-recovery.md` (design D12) and add a one-line pointer to it under "Consequences" in `docs/decisions/0008-delivery-claim-and-lease.md`

## 2. Configuration

- [x] 2.1 Add `retry_base_delay_seconds: float = Field(5.0, gt=0)` and `retry_max_delay_seconds: float = Field(900.0, le=86400)` to `Settings` in `app/config.py`, with a `field_validator` on the max that rejects values below the base (error names `RETRY_MAX_DELAY_SECONDS`); declare the base first
- [x] 2.2 Unit tests in `tests/unit/test_config.py`: retry defaults, custom values (`0.5` / `60`), invalid base (`0`, `-1`, `fast`), max below base, max above `86400`, `.env.example` values load
- [x] 2.3 Check `.env.example` and `docs/dev-environment.md` still list both settings with the defaults (no change expected)

## 3. Migration

- [x] 3.1 Add `Index("ix_deliveries_lease_expires_at", lease_expires_at, postgresql_where=text("status = 'processing'"))` to `Delivery.__table_args__` in `app/deliveries/models.py`
- [x] 3.2 Generate migration `0007` (`alembic revision --autogenerate -m "index delivery leases"`), set revision `0007` / `down_revision = "0006"`, review by hand (partial `WHERE`, nothing else in the diff), format it; downgrade drops the index
- [x] 3.3 Apply with `alembic upgrade head`, then verify the `downgrade -1` / `upgrade head` round-trip

## 4. Retry policy (pure functions)

- [x] 4.1 Create `app/worker/retry.py`: `parse_retry_after(value: str | None, now: datetime) -> float | None` (digits → seconds; HTTP-date → seconds from `now`; negative, decimal, garbage, past date → `None`)
- [x] 4.2 Add `backoff_seconds(attempt_number, *, base, cap, retry_after=None, jitter=random.uniform)` per design D2 (exponential, capped, `Retry-After` floor capped, +0–20 % jitter on top)
- [x] 4.3 Add `Decision` and `decide(result, attempt_number, max_attempts, *, base, cap, jitter)` per the table in design D1
- [x] 4.4 In `app/worker/results.py`: add `retry_after: float | None` to `AttemptResult`; add `CODE_DNS_ERROR` (`UrlRejected` with reason `host_not_resolvable` → `retryable_error` / `dns_error`, fixed message) and `CODE_LEASE_EXPIRED` with its fixed message; remove `delivery_outcome` and `REASON_RETRIES_NOT_ENABLED`; add `REASON_MAX_ATTEMPTS_EXHAUSTED`
- [x] 4.5 Unit tests `tests/unit/test_worker_retry.py`: backoff for attempts 1–6 with jitter fixed to 0 and to the maximum (5/6, 10/12, 20/24 s …), cap (`30` → 30–36), 1000 random delays within range and not all equal; `Retry-After` larger, smaller, beyond the cap; parsing (seconds, HTTP-date, `soon`, `-5`, `1.5`, past date, `None`); every row of the decision table including `max_attempts` 1, permanent error with attempts left, `Retry-After` on the last attempt
- [x] 4.6 Update `tests/unit/test_worker_results.py`: `host_not_resolvable` → `dns_error` retryable, other `UrlRejected` reasons still `url_rejected` permanent, message without host; remove the `delivery_outcome` tests

## 5. Sender

- [x] 5.1 In `app/worker/sender.py`: when the response status is classified `retryable_error`, parse its `Retry-After` header with `parse_retry_after` and set `AttemptResult.retry_after`; never log or store the raw header
- [x] 5.2 Unit tests in `tests/unit/test_worker_sender.py` (respx): `429` + `Retry-After: 120` → `retry_after` 120; `503` + HTTP-date; invalid value → `None`; `400` + `Retry-After` → `None`; unresolvable host (resolver faked) → no request, `dns_error`, `retryable_error`; host resolving to a private IP still `url_rejected`

## 6. Claim, lease recovery and finish

- [x] 6.1 In `app/worker/claim.py`: extend `_CLAIM` to `status IN ('pending', 'retry_scheduled')` and return `max_attempts`; add `max_attempts` to `Job`
- [x] 6.2 Add the recovery statement from design D4 (`_RECOVER_EXPIRED`) and run it at the start of `claim_in_transaction`, before the claim, in the same transaction; return the recovered rows alongside the jobs
- [x] 6.3 Rework `finish(session, job, result, decision)` per design D5: delivery `UPDATE` first (fenced; `retry_scheduled` sets `next_attempt_at = now() + delay` and leaves `completed_at` null; terminal states set `completed_at`), then the attempt `UPDATE` with `outcome IN ('in_progress', 'abandoned')`
- [x] 6.4 Integration tests in `tests/integration/test_worker_claim.py` for claiming: due `retry_scheduled` claimed as attempt 2 (attempt 1 untouched); not-due retry not claimed; `cancelled` not claimed; disabled destination's `retry_scheduled` paused; 5 concurrent claimers over 50 mixed `pending` / `retry_scheduled` deliveries → disjoint and complete
- [x] 6.5 Integration tests for finish: `retry_scheduled` state (lease null, `completed_at` null, `last_error_code`, `next_attempt_at` = attempt `finished_at` + 5–6 s; attempt 3 → 20–24 s; cap; `Retry-After` 120 → 120–144 s; beyond cap → 900–1080 s; shorter than backoff ignored); exhausted → `dead_letter` / `max_attempts_exhausted`; permanent → `dead_letter` with attempts left; success after a retry clears `last_error_code`; CHECK constraints hold in every case
- [x] 6.6 Integration tests for recovery (`tests/integration/test_worker_recovery.py`, leases expired by `UPDATE … SET lease_expires_at = now() - interval '1 second'`): attempt → `abandoned` / `lease_expired` / `finished_at`, delivery → `retry_scheduled` due now; lease not expired untouched; last allowed attempt → `dead_letter` / `max_attempts_exhausted`, no new attempt; disabled destination → `retry_scheduled`, not claimed; 3 concurrent recover+claim over 10 expired deliveries → exactly one new attempt each
- [x] 6.7 Integration tests for fencing after recovery: stale finish with bumped `attempt_count` (existing test still passes); late `200` after recovery + re-claim → delivery unchanged, attempt 1 `success`, attempt 2 still `in_progress`; late `500` after the delivery `succeeded` → delivery unchanged

## 7. Worker loop

- [x] 7.1 In `app/worker/__main__.py`: `_process` computes `retry.decide(...)` from the result, `job.attempt_number`, `job.max_attempts` and the retry settings, then calls `finish`; log lines per design D11 (`delivery.retry_scheduled` with `delay_seconds`, `delivery.dead_lettered` with `reason`, `delivery.lease_expired` per recovered row); remove the "once reclaim exists" comments
- [x] 7.2 Integration tests in `tests/integration/test_worker_dispatch.py` (respx, worker `run` in-process, small `RETRY_BASE_DELAY_SECONDS`): `500` with `max_attempts` 5 → `retry_scheduled` (replaces the `retries_not_enabled` test); `503` then `200` → `succeeded`, `attempt_count` 2, same body and `Idempotency-Key`, `X-Webhook-Observatory-Attempt: 2`; always `503` with `max_attempts` 3 → exactly 3 requests, `dead_letter`; `max_attempts` 1; `503` then `410`; snapshot of `max_attempts` after a destination `PATCH`; timeout → `retry_scheduled` / `timeout`; no request before `next_attempt_at`; host turns private between attempts → `destination_rejected`, no second request; host unresolvable → `retry_scheduled` / `dns_error`; `DEBUG` log capture over a retried-then-dead-lettered delivery contains no auth value, URL token or body marker

## 8. Cancel endpoint

- [x] 8.1 Add `cancel(session, delivery_id)` to `app/deliveries/service.py` per design D8 (`session.get(Delivery, id, with_for_update=True)`; `None` → not found; `cancelled` → return unchanged; `pending` / `retry_scheduled` → set `cancelled`, `completed_at`, `updated_at`, commit; otherwise raise `NotCancellable(status)`)
- [x] 8.2 Add `POST /deliveries/{delivery_id}/cancel` to `app/deliveries/router.py` (`response_model=DeliveryRead`, `404` for unknown, `409` with detail `Delivery is <status> and cannot be cancelled.`, documented `responses` for 404/409)
- [x] 8.3 Integration tests in `tests/integration/test_deliveries_api.py`: cancel `pending` (shape, `completed_at`, `GET` agrees); cancel `retry_scheduled` (keeps `attempt_count`, `last_error_code`, attempts); cancel twice → `200` unchanged (`completed_at`, `updated_at` equal); `processing` → `409` problem+json (`title`, `status`, `detail` mentions `processing`, `instance`), delivery unchanged; `succeeded` and `dead_letter` → `409`; `409` while `processing` then `200` once `retry_scheduled`; paused delivery of a disabled destination; unknown `404`; malformed `422` with `loc`; unauthenticated `401` and delivery still `pending`; no auth value or URL token in `200` / `409` bodies
- [x] 8.4 Integration tests with the worker: a cancelled `retry_scheduled` delivery is never sent after `next_attempt_at` passes (and not after re-enabling its destination); race test — 20 due `pending` deliveries, cancel requests and claimers run concurrently → each delivery is either `cancelled` with no attempt and a `200`, or attempted exactly once with a `409`; a held-lock test (session A holds the claim transaction open, cancel waits and then answers `409`)

## 9. Failure table acceptance (`docs/reliability.md`)

- [x] 9.1 Worker killed during the HTTP call: `tests/integration/test_worker_recovery.py` end to end — claim, drop the job without finishing, expire the lease, run a second worker → attempt 1 `abandoned`, request with attempt `2` and the same `Idempotency-Key`, delivery `succeeded`
- [x] 9.2 Database down in the worker: claim failure logged and survived (existing test, now with a `retry_scheduled` delivery too); finish failure (sessionmaker raising in TX2) → `worker.finish_failed`, then lease expiry → attempt 1 `abandoned`, second request, `succeeded` with `attempt_count` 2
- [x] 9.3 Destination accepts but closes the connection (respx side effect `httpx.RemoteProtocolError`) → `retryable_error`, `retry_scheduled`, retried
- [x] 9.4 Check the remaining rows are covered and note the test name next to each row in the PR description: two workers poll at once (6.4), DB down during ingest (existing ingest atomicity test), destination timeout (7.2), `429` with `Retry-After: 120` (6.5), stale worker finishes after reclaim (6.7)

## 10. Docs and quality gates

- [x] 10.1 Update `docs/api.md`: cancel route (drop "arrives with", `200` + delivery, `409` rule, cancel twice is `200`), mention `retry_scheduled` / `cancelled` in the deliveries section
- [x] 10.2 Update `docs/reliability.md`: claim SQL and recovery statement as implemented (remove the "implemented in `deliver-events`" note and the `OR` branch), finish with lock order, backoff formula with jitter on top of `Retry-After`, classification table (`dns_error`, `Retry-After` on any retryable response), `results.py` vs `retry.py`, cancel
- [x] 10.3 Update `docs/domain.md` (state diagram: `processing → retry_scheduled` on lease expiry; reasons table: `max_attempts_exhausted` also after an expired lease, `retries_not_enabled` historical), `docs/data-model.md` (lease index created; `lease_expired` / `dns_error` codes), `docs/security.md` (unresolvable host: no request, retried), `docs/architecture.md` (`retry.py` no longer "future"; recovery step in the worker flow), `docs/testing.md` if a listed case changed
- [x] 10.4 Run `docker compose run --rm api ruff check . --fix` and `ruff format .`; both clean
- [x] 10.5 Run full `docker compose run --rm api pytest`; all green
- [x] 10.6 Check `/docs`: the cancel operation shows `200` (`DeliveryRead`), `404`, `409`, `422`; no response model exposes a URL, auth value or request headers
- [x] 10.7 Demo check with Compose (`ALLOW_PRIVATE_DESTINATIONS=true`): destination `http://httpbin:8080/status/503` with `max_attempts` 3 → watch `retry_scheduled` with growing `next_attempt_at`, then `dead_letter` / `max_attempts_exhausted` with three attempts; cancel a `retry_scheduled` delivery (`200`) and a `dead_letter` one (`409`); destination `http://httpbin:8080/delay/3` (longer delays hit go-httpbin's own read timeout, which answers `400` to a POST), `docker compose kill worker` mid-request, `docker compose up -d worker` → after the lease the attempt is `abandoned` and the delivery is attempted again
- [x] 10.8 Mark the change ✅ in `docs/roadmap.md` when archiving
