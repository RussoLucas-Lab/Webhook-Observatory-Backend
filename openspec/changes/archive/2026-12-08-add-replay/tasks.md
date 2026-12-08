## 1. Kick-off

- [x] 1.1 Confirm the five Open Questions in `design.md` with the developer (replay target, disabled destination, status for an unknown / other-project destination, repeated replays and idempotency, response status and link to the origin); update specs/design/tasks if any answer differs from the recommendation
- [x] 1.2 Mark `add-replay` as 🟨 (in progress) in `docs/roadmap.md`
- [x] 1.3 Confirm no schema change is needed: `docker compose run --rm api alembic check` reports no pending operations (`is_replay` and the `WHERE NOT is_replay` unique index exist since migration `0006`); no migration is written for this change

## 2. Request schema and service

- [x] 2.1 Add `ReplayCreate` to `app/deliveries/schemas.py` (`destination_id: UUID`, `model_config = ConfigDict(extra="forbid")`)
- [x] 2.2 Add the error types `EventNotFound`, `DestinationNotInProject` and `DestinationDisabled` to `app/deliveries/service.py`
- [x] 2.3 Add `replay(session, event_id, destination_id) -> DeliveryRead` to `app/deliveries/service.py` per design D3: select `Event.id` + `IngestEndpoint.project_id` (never `raw_body`); `session.get(Destination, destination_id, with_for_update={"read": True})`; raise in the order of design D4, rolling back first; insert `Delivery(event_id, destination_id, max_attempts=destination.max_attempts, is_replay=True)`; commit; refresh; log `delivery.replay_created` with ids only (design D9)
- [x] 2.4 Update the module docstring of `app/deliveries/service.py` ("reads, cancel and replay")

## 3. Route

- [x] 3.1 Add `POST /events/{event_id}/replay` to `app/events/router.py` (`status_code=201`, `response_model=DeliveryRead`, body `ReplayCreate`, documented `responses` for `404`, `409` and `422`)
- [x] 3.2 Map the service errors: `EventNotFound` → `HTTPException(404, "Event not found.")`; `DestinationNotInProject` → `RequestValidationError` with `loc` `("body", "destination_id")` and a fixed message; `DestinationDisabled` → `HTTPException(409, "Destination is disabled and cannot receive new deliveries.")`
- [x] 3.3 Check `/docs`: the operation shows the `ReplayCreate` body and `201` (`DeliveryRead`), `404`, `409`, `422`; no response model exposes a URL, auth value or request headers

## 4. API tests (`tests/integration/test_replay_api.py`)

- [x] 4.1 "Replay an event to a destination": replay of a `dead_letter` event (exact member set, `pending`, `attempt_count` 0, `is_replay` true, `next_attempt_at == created_at`, null fields, new id); readable through `GET /deliveries/{id}`, `GET /deliveries?event_id=` and event detail (oldest first, replay last); `max_attempts` taken from the destination now (5 → 2) while the earlier delivery keeps 5; replay after `succeeded`; event of a revoked endpoint; event that never had a delivery
- [x] 4.2 "A replay never changes the event or its earlier deliveries": snapshot `GET /deliveries/{L}` and its attempts, the event detail and `/body` before and after a replay and compare for equality (including `updated_at` / `completed_at`); `retry_scheduled` earlier delivery keeps `attempt_count` and `next_attempt_at`
- [x] 4.3 "The replay destination must be an active destination of the event's project": unlinked destination of the same project → `201`; destination unlinked after the event → `201`; unknown destination → `422` with `loc` `["body", "destination_id"]`; other project → same `422`; disabled → `409` problem+json (`title`, `status`, `detail` mentions `disabled`, `instance`) and no new row; re-enabled → `201`; delivery row count unchanged after every error
- [x] 4.4 Race with disabling: a second connection runs `UPDATE destinations SET status = 'disabled' …` and holds the transaction open; the replay request does not complete while the lock is held; after the commit it answers `409` and no delivery exists
- [x] 4.5 "Replay requests are validated": unknown event → `404`; unknown event + unknown destination → `404`; malformed event id → `422` with `loc` ending `"event_id"`; body `{}` and no body → `422`; malformed `destination_id` → `422`; extra member (`"body"`) → `422` with `loc` `["body", "body"]`; no row created in any case
- [x] 4.6 "Every replay request creates its own delivery": two sequential replays → two ids, three deliveries (one `is_replay` false, two true); five concurrent requests (`asyncio.gather`) → five `201` and five distinct rows; replay while the earlier delivery is `processing` → `201` and that delivery unchanged; replays to `D1` and `D2` → one new delivery each
- [x] 4.7 "Replay is admin-only and exposes no secrets": no `Authorization` header and wrong key → `401` with `WWW-Authenticate: Bearer`, no new row; `201` / `409` / `422` bodies contain no auth value (`dest-secret-123`), URL token (`url-token-777`) or payload marker (`payload-marker-555`)

## 5. Worker-path tests (`tests/integration/test_replay_dispatch.py`, respx, worker `run` in-process)

- [x] 5.1 Demo flow: destination answering `500` (small `max_attempts`, fast retries) → `dead_letter` / `max_attempts_exhausted`; `PATCH` the URL to one answering `200`; replay; run the worker → exactly one request to the new URL and none to the old one, replay `succeeded` with one `success` attempt, original still `dead_letter` with its attempts
- [x] 5.2 Request content: body byte-for-byte `{ "b":1,  "a" :2 }`, `Content-Type` preserved, `Idempotency-Key` and `X-Webhook-Observatory-Delivery-Id` equal the replay id and differ from the original delivery id, `X-Webhook-Observatory-Event-Id` is the event id, `X-Webhook-Observatory-Attempt` is `1`; binary body without content type → 5 bytes, no `Content-Type`; sender's `X-Request-Id` / `Authorization` not forwarded
- [x] 5.3 The replay request does not contact the destination: with the worker not running, the respx route has no calls, `fake_dns` recorded no lookup during the replay request, and the delivery is `pending`
- [x] 5.4 Destination URL that became unsafe (host now resolves to `10.1.2.3`, private destinations not allowed): replay is `201`, then no request and `dead_letter` / `destination_rejected`
- [x] 5.5 Failing replay with `max_attempts` 2 and always `503`: exactly two requests, same `Idempotency-Key`, attempts `1` and `2`, `dead_letter` / `max_attempts_exhausted`
- [x] 5.6 Two replays of the same event: two requests with different `Idempotency-Key` and the same event id header, both `succeeded`
- [x] 5.7 Cancel and pause: a `pending` replay is cancelled (`200`, `is_replay` true) and never sent; a `pending` replay whose destination is disabled afterwards stays `pending` and is sent after re-enabling
- [x] 5.8 Logs: `DEBUG` capture over a replay request plus its delivery contains `delivery.replay_created` and none of the auth value, URL token or payload marker

## 6. Docs

- [x] 6.1 Update `docs/api.md`: replay row (`201` + delivery; `404` unknown event; `422` unknown / other-project destination or invalid body; `409` disabled destination), a short paragraph under Events (one destination per request, linked or not, same project, every request creates a delivery), remove "`replay` arrives with `add-replay`"
- [x] 6.2 Update `docs/reliability.md` § Replay: the rules as implemented (snapshot of `max_attempts` now, current destination config at send time, share lock against a concurrent disable, no URL check at request time, not idempotent, statuses), and keep the "new `Idempotency-Key`" note consistent
- [x] 6.3 Update `docs/domain.md` (rule 3 is about automatic deliveries; rule 6 also refuses replays to a disabled destination; glossary line for Replay names the destination), `docs/architecture.md` (the `deliveries/` line: "read API, cancel, replay"), and `docs/testing.md` if a listed case changed
- [x] 6.4 Check `docs/data-model.md` still matches (no change expected: `is_replay` and the partial unique index are already documented)

## 7. Quality gates

- [x] 7.1 Run `docker compose run --rm api ruff check . --fix` and `ruff format .`; both clean
- [x] 7.2 Run full `docker compose run --rm api pytest`; all green, and every scenario of `specs/replay/spec.md` maps to a test from groups 4–5
- [x] 7.3 Demo check with Compose (`ALLOW_PRIVATE_DESTINATIONS=true`), the scenario of `docs/product.md`: destination `http://httpbin:8080/status/500` linked to an endpoint → post the sample payload → watch `retry_scheduled` then `dead_letter` / `max_attempts_exhausted` → `PATCH` the URL to `http://httpbin:8080/status/200` → `POST /api/v1/events/{id}/replay` → new delivery `succeeded`; show both attempt histories; also try a disabled destination (`409`) and an unknown one (`422`)
- [x] 7.4 Mark the change ✅ in `docs/roadmap.md` when archiving
