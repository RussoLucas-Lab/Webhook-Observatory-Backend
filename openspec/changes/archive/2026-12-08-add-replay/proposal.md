## Why

A delivery that ends in `dead_letter` stays there: `docs/domain.md` rule 8 says "the way forward is
a replay", and there is no replay yet. After the operator fixes a destination (wrong URL, expired
credential, outage over) the stored event cannot be sent again without asking the provider to
re-send it. This change adds the missing step and with it completes the V1 demo in
`docs/product.md`: fail → retries → dead letter → fix URL → **replay** → success.

Name and scope are taken as-is from `docs/roadmap.md`: `POST /events/{id}/replay` creates a new
delivery (`is_replay`) with the original payload; the event and its earlier deliveries are not
touched; the new delivery runs through the normal worker path.

## What Changes

- **New admin route** `POST /api/v1/events/{event_id}/replay` with body
  `{ "destination_id": "<uuid>" }` → `201` with the new delivery (the existing delivery
  representation). The delivery is `pending`, `attempt_count` `0`, `is_replay` `true`, due
  immediately, with `max_attempts` copied from the destination's current value.
- **Target:** exactly one destination per request, named in the body. It must belong to the event's
  project and be `active`; it does not have to be linked to the event's endpoint (as
  `docs/reliability.md` already says). The event's endpoint may be `disabled` or `revoked`: those
  states govern ingest, not what is done with stored events.
- **Nothing is rewritten.** The event (body, headers, query, `received_at`) and every earlier
  delivery and attempt stay exactly as they were, whatever their state. A replay is allowed
  regardless of what earlier deliveries of the same event and destination are doing.
- **Normal worker path.** The API only inserts a row; it never contacts the destination. The worker
  claims the replay like any other delivery: current destination URL and auth header, URL safety
  validation before every attempt, no redirects, retries with backoff, dead letter, lease recovery,
  cancel. No worker code changes.
- **Same bytes, new identity.** The destination receives the stored body byte-for-byte with the
  stored content type. `Idempotency-Key` is the *new* delivery's id (ADR-0002: a replay is
  intentional re-processing); `X-Webhook-Observatory-Event-Id` is still the original event id.
- **Errors (problem+json):** unknown event → `404`; malformed event id, missing/malformed
  `destination_id`, unknown body member, unknown destination or destination of another project →
  `422`; disabled destination → `409`; no valid admin key → `401`. On any error no delivery is
  created.
- **No migration.** `deliveries.is_replay` and the partial unique index
  `(event_id, destination_id) WHERE NOT is_replay` (replays exempt) were created by migration
  `0006` for this change. No new table, column, index, enum value or setting.
- **No new ADR.** ADR-0002 already records "replays are new deliveries with new idempotency keys";
  ADR-0001, 0006 and 0008 are respected unchanged.

Five decisions with real trade-offs are listed as Open Questions in `design.md`, each with options
and a recommendation. Specs and tasks assume the recommended options; nothing is implemented until
the developer confirms them.

Non-goals (explicitly out of scope):

- Replaying with an edited payload or edited headers → `replay-with-edited-payload` (roadmap,
  possible future change). The stored bytes are sent as they are.
- Forwarding the sender's original headers or query string. The worker does not forward them for
  automatic deliveries either (`delivery-dispatch`); a replay is no different.
- "Retry now" for an existing delivery, or re-opening a `dead_letter` delivery. Finished deliveries
  stay finished (`docs/README.md`: replay only).
- Making the replay request itself idempotent. Two requests create two deliveries (see Open
  Question 4).
- HMAC verification, deduplication, structured logs, metrics, retention → their own roadmap changes.
- Possible future changes noted, not done here: replaying to every destination currently linked to
  the endpoint in one request; `POST /deliveries/{id}/replay` as a shortcut that takes the
  destination from a delivery; a `replay_of_delivery_id` link; refusing a replay while another
  delivery of the same event and destination is still open; an `Idempotency-Key` request header on
  the replay route; bulk replay (all `dead_letter` deliveries of a destination); an `is_replay`
  filter on `GET /deliveries`; an `X-Webhook-Observatory-Replay` header for destinations; an audit
  log of who replayed what.

## Capabilities

### New Capabilities
- `replay`: the operator creates a new delivery from a stored event to a chosen destination
  (`POST /api/v1/events/{event_id}/replay`): request and response contract, which destinations are
  accepted, what is left untouched, how the replay is delivered, error responses, and what is never
  exposed.

### Modified Capabilities

None. The existing requirements already hold for replays and are not changed: the delivery
representation has `is_replay` (`deliveries`), event detail lists "all deliveries of the event"
(`events`), ingest keeps creating automatic deliveries with `is_replay` `false` (`event-capture`),
and the worker's claim, request, validation, retry and recovery rules apply to any delivery
(`delivery-dispatch`). The `replay` spec adds scenarios that show a replay going through them.

## Impact

- Code: `app/deliveries/service.py` (new `replay` function and its small error types),
  `app/deliveries/schemas.py` (`ReplayCreate` request body), `app/events/router.py` (the route and
  the error mapping). Nothing under `app/worker/`, no model change, no migration, no new setting.
- API: one new admin route. No change to existing representations.
- Infra: none. No new dependency, no new service.
- Tests: integration tests for the endpoint (success shape, original event and deliveries
  unchanged, every error status, authentication, secrets), for delivery through the worker (bytes
  and headers, fixed URL, unsafe URL, retries, cancel) and for the race with disabling a
  destination. No new unit-testable pure logic.
- Docs: `docs/roadmap.md` (🟨 now, ✅ on archive); `docs/api.md` (replay row with its status codes,
  drop "arrives with `add-replay`"); `docs/reliability.md` (Replay section: rules and error
  statuses as implemented); `docs/domain.md` (rule 6 also covers replays; rule 3 is about automatic
  deliveries only); `docs/architecture.md` (the `deliveries/` line no longer says "replay:
  add-replay"); `docs/testing.md` if a listed case changes. No ADR changes.
