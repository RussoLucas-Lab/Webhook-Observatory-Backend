## Context

`add-retries-and-dead-letter` made deliveries end truthfully: `succeeded`, `dead_letter` with a
reason, or `cancelled`. Nothing can be done with a finished delivery, by design (`docs/README.md`:
"replay only"). This change adds the one way forward: create a **new** delivery from a stored event.

What exists today, checked against the code:

- `deliveries.is_replay boolean NOT NULL DEFAULT false` (migration `0006`,
  `app/deliveries/models.py`) and the partial unique index `uq_deliveries_event_id_destination_id`
  on `(event_id, destination_id) WHERE NOT is_replay`. Both were created for this change; a test
  (`tests/integration/test_delivery_constraints.py`) already proves a second row with
  `is_replay = true` is accepted. `DeliveryRead` already exposes `is_replay`.
- Automatic deliveries are created only by `app/events/service.py::store_event`
  (`_CREATE_DELIVERIES`): an `INSERT … SELECT` over the endpoint's routes with
  `JOIN destinations … WHERE d.status = 'active' FOR SHARE OF d`. The share lock is what makes
  "once a disable has returned, no new delivery is created" true.
- The worker does not look at `is_replay`. `_CLAIM` (`app/worker/claim.py`) takes any
  `pending` / `retry_scheduled` delivery that is due and whose destination is `active`, and reads
  the event body, content type and the destination's **current** URL, timeout and auth header in
  the same transaction. `sender.build_headers` sets `Idempotency-Key` from the delivery id.
- `app/deliveries/service.py` holds reads and `cancel`; `app/events/router.py` holds the
  `/events/...` routes and already depends on the deliveries service for event detail.
- `GET /events/{id}` returns "all deliveries of the event", oldest first, with no `is_replay` filter.
- Destinations are never deleted (only disabled); events and endpoints are never deleted either
  (retention is a later change).
- Docs already sketch the endpoint: `docs/api.md` (`body: { "destination_id": "…" }` → `201` new
  delivery) and `docs/reliability.md` § Replay (any `active` destination of the project, linked or
  not; original body and content type; nothing else modified).

Constraints: PostgreSQL is the only stateful dependency and the queue (ADR-0001); a replay is a new
delivery with a new idempotency key (ADR-0002); single admin key (ADR-0003); body stored and sent
byte-exact (ADR-0004); destination URL validated before every attempt, no redirects (ADR-0006);
claim / lease / fencing unchanged (ADR-0008, ADR-0009); the API never calls destinations
(`docs/architecture.md`); never a transaction open during an outbound call.

## Goals / Non-Goals

**Goals:**
- One request creates one new delivery for a stored event and a chosen destination.
- The event and every earlier delivery and attempt are left exactly as they were.
- A replay is an ordinary row in the queue: the worker needs no change and no special case.
- A replay cannot be created for a destination that has just been disabled (same guarantee as
  ingest).
- No migration, no new setting, no new dependency.
- Every spec scenario is a test; the V1 demo scenario of `docs/product.md` runs end to end.

**Non-Goals:**
- Edited payload or headers → `replay-with-edited-payload`. "Retry now" / re-opening a finished
  delivery. Bulk replay. Idempotent replay requests. A link from a replay to the delivery it
  "repeats". An `is_replay` list filter. A replay marker header for destinations. All noted as
  possible future changes in the proposal.

## Decisions

### D1. A replay is just an `INSERT` into the queue

The whole feature is one new row in `deliveries`:

| Column | Value | Why |
|---|---|---|
| `id` | new UUID | it is the `Idempotency-Key`; a new one tells the destination "process this again" (ADR-0002) |
| `event_id` | the event | the body is **not** copied: the worker reads `events.raw_body` when it claims, so the bytes sent are the stored bytes (ADR-0004) |
| `destination_id` | from the request | |
| `status` | `pending` (column default) | |
| `attempt_count` | `0` (column default) | a replay starts its own attempt history |
| `max_attempts` | the destination's current value | snapshot rule (domain rule 5), taken now, not copied from an old delivery |
| `next_attempt_at`, `created_at`, `updated_at` | `now()` (column defaults) | all three are the transaction's start time, so `next_attempt_at = created_at`: due at once |
| `is_replay` | `true` | exempts the row from the "one automatic delivery" unique index and marks it for the operator |

Nothing in the row says which URL to call. The worker reads the destination when it claims
(`claim_in_transaction` in `claim.py`), which is exactly why "fix the URL, then replay" works, and why
a replay created before a URL fix would also use the fixed URL.

Alternative considered: copying body and URL onto the delivery ("self-contained job"). Rejected:
it duplicates up to 1 MiB per replay, creates a second copy of data that must stay byte-exact, and
would bypass the "current destination URL" rule the worker already follows.

### D2. Route in `events`, logic in `deliveries`

- `POST /api/v1/events/{event_id}/replay` is added to `app/events/router.py` (the path is under
  `/events`, and that router already imports `DeliveryRead`).
- `app/deliveries/service.py` gets `replay(session, event_id, destination_id) -> DeliveryRead`,
  next to `cancel`. Deliveries are that module's responsibility; `docs/architecture.md` already
  places replay there. It imports the `Event`, `IngestEndpoint` and `Destination` **models** only
  (as `app/worker/claim.py` does), so there is no import cycle with `app/events/service.py`.
- `app/deliveries/schemas.py` gets the request body:

```python
class ReplayCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")   # {"body": …} is rejected, not silently ignored
    destination_id: UUID
```

  `extra="forbid"` matters more than usual here: a client that believes it can send an edited
  payload must get a `422`, not a `201` for the unedited one.
- Thin router: it calls the service and maps three small exceptions (D4). The route sits under
  `api_router`, so the admin dependency applies and runs first.

### D3. One short transaction, with a share lock on the destination

```sql
BEGIN;

-- 1. The event and its project. Two small columns: never raw_body, headers or query.
SELECT e.id, ep.project_id
FROM events e
JOIN ingest_endpoints ep ON ep.id = e.endpoint_id
WHERE e.id = :event_id;
-- no row → 404

-- 2. The destination, share-locked.   session.get(Destination, id, with_for_update={"read": True})
SELECT * FROM destinations WHERE id = :destination_id FOR SHARE;
-- no row, or project_id <> the event's project → 422
-- status = 'disabled'                           → 409

-- 3. The delivery.                              session.add(Delivery(...)); flush
INSERT INTO deliveries (id, event_id, destination_id, max_attempts, is_replay)
VALUES (:id, :event_id, :destination_id, :destination_max_attempts, true)
RETURNING status, attempt_count, next_attempt_at, created_at, updated_at;

COMMIT;
-- then refresh and return DeliveryRead
```

- **Why lock the destination at all.** Without a lock this is "check status, then insert": a
  `PATCH … {"status": "disabled"}` could commit between the two, and a delivery would be created
  for a destination the operator has just switched off. Harmless-looking (it would only pause),
  but it breaks a promise the system already makes for ingest. With `FOR SHARE`, the replay and the
  disable are serialised: `PATCH` takes `FOR UPDATE` on the same row
  (`destinations.service.update`), and the two lock modes conflict. Either the replay commits first
  (the delivery exists, then the destination is disabled and the delivery pauses), or the disable
  commits first and the replay, which was waiting, re-reads the row and answers `409`.
- **Why `FOR SHARE` and not `FOR UPDATE`.** Share locks are compatible with each other, so many
  replays and many ingests to the same destination run in parallel. Only a writer of the
  destination row (a `PATCH`) has to wait, for a few milliseconds. It is the same lock ingest takes
  in `_CREATE_DELIVERIES`, for the same reason.
- **The worker is not affected.** `_CLAIM` uses `FOR UPDATE OF d` (delivery rows only) and reads
  destinations without locking them, so a replay in progress never delays a claim.
- **No deadlock.** This transaction takes one explicit row lock (the destination) and then
  inserts. Nothing else takes a destination lock and then waits for something a replay holds.
- **`max_attempts` is read under the lock**, so the snapshot is the value of a committed state of
  the destination, not a half-applied update.
- **No lock on the event.** Events are immutable and are never deleted today; the `INSERT` itself
  takes a `FOR KEY SHARE` lock on the referenced event and destination rows (foreign keys), which
  is enough to keep them from disappearing mid-insert. See Risks for `add-retention`.
- **Transaction boundaries.** One transaction, three statements, no network I/O: no DNS lookup, no
  URL validation, no request to the destination. On every error path the transaction is rolled
  back before the response is built, releasing the share lock; nothing has been written.
- **Why the URL is not validated here.** Validation needs DNS, which can take seconds and must
  never happen while holding a lock or a transaction (the rule `destinations.service` follows). It
  would also be a check at the wrong moment: the address that matters is the one at send time, and
  the worker validates before every attempt (ADR-0006). A replay to a destination whose URL has
  become unsafe is therefore created (`201`) and then dead-lettered `destination_rejected` without
  any request being sent, exactly like an automatic delivery.

### D4. Errors, in a fixed order

| Order | Condition | Response | How |
|---|---|---|---|
| 1 | No valid admin key | `401` | router dependency, before anything else |
| 2 | Malformed `event_id`, missing / malformed `destination_id`, body not an object, extra member | `422` + `errors` | FastAPI / Pydantic |
| 3 | No such event | `404` `Event not found.` | `service.EventNotFound` → `HTTPException(404)` |
| 4 | No such destination, or it belongs to another project | `422` + `errors[].loc = ["body", "destination_id"]`, msg `Destination not found in the event's project.` | `service.DestinationNotInProject` → `RequestValidationError` (the pattern `destinations.router._problems` uses for an unsafe URL) |
| 5 | Destination `disabled` | `409` `Destination is disabled and cannot receive new deliveries.` | `service.DestinationDisabled` → `HTTPException(409)` |

- **`404` only for the resource in the URL.** `404` on `/events/{id}/replay` means "that event
  does not exist". A reference inside an otherwise well-formed body that cannot be resolved is a
  problem with the *request content*: `422`, with `loc` telling the client which member is wrong.
  (Open Question 3.)
- **One answer for "unknown" and "other project".** From the event's point of view both mean the
  same: this id is not a destination this event can be sent to. One error type, one message, one
  code path. Cross-project is already `422` when linking.
- **`409` for disabled.** The request is well-formed and refers to things that exist; it conflicts
  with the current *state* of the destination, and repeating it later (after re-enabling) can
  succeed. That is what `409` is for, and how the project already uses it (revoked endpoint,
  non-cancellable delivery). (Open Question 2.)
- No error body contains the destination URL, the auth header or anything from the event. The
  `detail` strings are fixed text.

### D5. Which destination, and which endpoint states

- **One destination per request, named explicitly** (Open Question 1). The response is one
  delivery, there is no "zero destinations" case, and the operator decides what gets re-sent.
- **Linked or not.** A route decides where *new events* go (domain glossary). A replay is an
  explicit operator action, so the only rules are "same project" (the tenancy boundary of routes)
  and "`active`" (domain rule 6). This also makes replay useful for a destination added after the
  event arrived, and for one that was unlinked since.
- **The event's endpoint status is ignored.** `disabled` and `revoked` mean "accept no more
  requests on this URL" (domain rule 9: events of a revoked endpoint are kept). The event is
  already stored; replaying it accepts nothing new.
- **Earlier deliveries are ignored.** No check on what the automatic delivery, or an earlier
  replay, is doing (Open Question 4).

### D6. The worker path, unchanged

Listed here because "no code change" is a claim worth verifying with tests rather than assuming:

- **Claim.** The new row matches `status IN ('pending','retry_scheduled') AND next_attempt_at <=
  now()` and is in the partial index `ix_deliveries_due` from the moment it commits. `ORDER BY
  next_attempt_at, d.id` puts it in line with everything else that is due: a replay does not jump
  the queue and is not starved by it.
- **Request.** `Job` is built from the event (`raw_body`, `content_type`) and the destination's
  current `url`, `timeout_ms` and auth header. `Idempotency-Key` and
  `X-Webhook-Observatory-Delivery-Id` are the replay's id; `X-Webhook-Observatory-Event-Id` is the
  original event id; `X-Webhook-Observatory-Attempt` starts at 1. The sender's original headers and
  query string are not forwarded, as for any delivery.
- **Safety.** `sender.send` validates the URL before every attempt; redirects are not followed.
- **Outcome.** `retry.decide` uses the replay's own `attempt_number` and `max_attempts`: retries
  with backoff, `Retry-After`, `dead_letter` with a reason, lease recovery, all as today.
- **Cancel / pause.** `POST /deliveries/{id}/cancel` and the "disabled destination pauses" join in
  the claim apply to a replay like to any `pending` delivery.
- **Unique index.** `uq_deliveries_event_id_destination_id` is `WHERE NOT is_replay`, so any
  number of replays per event and destination can exist next to the single automatic delivery.

### D7. Failure behaviour, case by case

| Failure | What happens |
|---|---|
| Database down during the replay request | `500` problem+json from the single handler; nothing was created. The client may retry. |
| Client times out / connection drops after the commit | The delivery exists and will be sent. A retry of the request creates a second replay (at-least-once for the operator too; see Open Question 4). |
| Destination disabled while the replay request is in flight | Serialised by the share lock (D3): either `201` and the delivery pauses, or `409` and nothing is created. |
| Destination disabled after the replay was created | Not claimed; stays `pending`; resumes when re-enabled, or can be cancelled. |
| Destination URL changed after the replay was created, before it is claimed | The attempt uses the URL as it is at claim time. |
| Destination still broken | The replay is retried and ends `dead_letter` on its own; the original stays as it was. The operator can replay again. |
| Worker not running | `201`; the delivery stays `pending` until a worker starts. |
| Two replay requests at the same time | Two deliveries (Open Question 4). |

### D8. No schema change, no migration

Nothing to add: the column, its default and the index exemption exist since `0006`. Task 1.3 runs
`alembic check` to confirm the models and the database still agree after the change (it must
report no pending operations).

Alternative considered: a nullable `replay_of_delivery_id` FK so a replay points at the delivery
it repeats. Not needed for the roadmap scope, and the route replays an *event*, not a delivery:
with the destination chosen freely (D5) there may be no "original" delivery at all. `event_id` +
`destination_id` + `is_replay` + `created_at` already let the operator read the history in order
(Open Question 5).

### D9. Logging

One `INFO` line from the API after the commit, ids only:
`delivery.replay_created delivery_id=… event_id=… destination_id=…`. Refusals are not logged
beyond the access log. Never the destination URL, the auth header, the event body or headers. The
worker's existing lines (`delivery.succeeded`, …) cover the rest; they do not distinguish replays.

### D10. No new ADR

ADR-0002 already states that replays are new deliveries with new idempotency keys. This change
adds no infrastructure, no new locking protocol (it reuses ingest's `FOR SHARE` on the
destination) and changes no earlier decision. The reasoning above lives in this design and, after
archive, in `docs/reliability.md` § Replay.

## Risks / Trade-offs

- [A double click, or a client retry after a timeout, sends the event twice with two different
  `Idempotency-Key`s] → accepted for this change and stated in the spec; consumers that must not
  process an event twice can deduplicate on `X-Webhook-Observatory-Event-Id`. A guard or an
  idempotent request is a possible future change (Open Question 4).
- [Nothing stops an operator from replaying to a destination that is still broken, or while the
  automatic delivery is still retrying] → each replay is bounded by its own `max_attempts` and can
  be cancelled; the admin API has a single trusted operator (ADR-0003).
- [A consumer that deduplicates per event id will *ignore* a replay] → inherent in "same event,
  new delivery"; documented in `docs/reliability.md`. A replay marker header is a possible future
  change.
- [The replay uses the destination as it is now, not as it was: URL, auth header, timeout and
  `max_attempts` may all differ from the original delivery] → intended (that is the "fix, then
  replay" flow); the original attempts keep the truthful history of what happened then.
- [Replay to an unlinked destination can send an event somewhere its endpoint never routed to] →
  limited to the same project and to `active` destinations, and it is an explicit admin action.
- [No URL check at request time: the operator gets `201` and learns about an unsafe URL only from
  the `dead_letter` delivery] → the safe side of the trade-off (no DNS in the request, one place
  that validates); the reason `destination_rejected` is explicit.
- [`add-retention` will delete events: an event deleted between step 1 and step 3 of D3 would make
  the `INSERT` fail its foreign key → `500`] → cannot happen today (nothing deletes events). When
  `add-retention` arrives it should either lock the event `FOR KEY SHARE` in step 1 or rely on its
  own rule "skip events with non-terminal deliveries"; noted there, not solved here.
- [A `PATCH` of a destination waits behind an in-flight replay, and vice versa] → both
  transactions are a few statements with no I/O; the wait is milliseconds.
- [Timing-sensitive race test] → tested with a held lock (a second connection updates the
  destination row and delays its commit) rather than with sleeps and luck.

## Migration Plan

1. No database migration. `docker compose up -d --build api` deploys the new route; the worker
   image does not need to change (rebuilding both is harmless).
2. Rollback: revert the code. Replays already created are ordinary deliveries: the previous version
   lists them (it already exposes `is_replay`) and its worker delivers them.

## Open Questions

Each has a recommendation; specs and tasks assume the recommended option. Task 1.1 confirms them
with the developer before any code is written.

1. **What does one replay request target?**
   - A. Exactly one destination, required `destination_id` in the body; any `active` destination
     of the event's project, linked or not (as `docs/api.md` and `docs/reliability.md` already
     say) — **recommended**. One request, one delivery, `201` with that delivery; no "nothing to
     replay to" case; works for a destination linked after the event arrived. Cost: replaying to
     three destinations is three requests, and the client has to know the destination id (it is on
     every delivery of the event).
   - B. No body: one replay per `active` destination currently linked to the event's endpoint
     (what ingest would do today). Closest to "send it again", but the response becomes a list,
     an endpoint with no active routes needs its own answer (`409`? `201` with `[]`?), and a
     dead-lettered delivery to one destination cannot be replayed without re-sending to the ones
     that succeeded.
   - C. Both: `destination_id` optional, all linked destinations when absent. Most flexible, two
     response shapes or an always-a-list response, twice the scenarios.
   - If B or C is chosen: the response body, the "Replay an event to a destination" requirement
     and the validation scenarios change; `docs/api.md` and `docs/reliability.md` need the new
     contract. The fan-out could reuse `_CREATE_DELIVERIES` with `is_replay = true`.
   - Variant of A to decide separately if wanted: require the destination to be *linked* to the
     event's endpoint. Stricter, but it blocks "replay to the destination I just added / unlinked"
     and contradicts `docs/reliability.md`; not recommended.
2. **Replay to a `disabled` destination.**
   - A. `409`, nothing created (as `docs/reliability.md`: "as long as it is `active`") —
     **recommended**. Consistent with domain rule 6 ("a disabled destination receives no new
     deliveries") and with ingest, which skips disabled destinations.
   - B. `201`: create the delivery and let it pause until the destination is re-enabled (the
     worker already skips it). No error case and no lock needed, but the operator gets a
     success-looking answer for something that will not be sent, and re-enabling later fires
     replays that may have been forgotten.
   - C. `422`. Simpler mapping (one status for every destination problem), but a disabled
     destination is a state conflict, not an invalid request; retrying after re-enabling works.
   - If B is chosen: drop D3's lock and the "Disabled destination", "Re-enabled" and race
     scenarios; add a "replay pauses" scenario instead.
3. **Status for a `destination_id` that does not exist or belongs to another project.**
   - A. `422` with `errors[].loc = ["body", "destination_id"]` for both — **recommended**. `404`
     keeps meaning "the URL does not exist"; the client is told which member is wrong; one code
     path. Cross-project is already `422` on the link route.
   - B. `404` "Destination not found." for unknown, `422` for another project (what the link route
     does, where the destination id is in the *path*). Familiar, but a `404` on
     `/events/{id}/replay` then has two meanings told apart only by `detail`.
   - C. `404` for both. Smallest surface, same ambiguity as B.
4. **Repeated replays: a second request while a delivery of the same event and destination is
   still `pending` / `processing` / `retry_scheduled`, and double clicks.**
   - A. Always allowed; every request creates a delivery; the request is not idempotent —
     **recommended**. Matches the roadmap ("→ new delivery"), no schema change, and it is honest
     about what the system promises (at-least-once, new key per replay). The operator can cancel
     an unwanted `pending` replay.
   - B. Refuse with `409` while an *open replay* of the same event and destination exists, enforced
     by a partial unique index `(event_id, destination_id) WHERE is_replay AND status IN
     ('pending','processing','retry_scheduled')` and `ON CONFLICT DO NOTHING`. Stops double
     clicks during the window with the database as referee (a nice locking lesson), but needs a
     migration, an extra error case, and it still allows a second replay as soon as the first
     finishes (milliseconds later against a healthy destination).
   - C. As B but counting *any* open delivery, automatic ones included. The operator would have to
     cancel a `retry_scheduled` automatic delivery before replaying after a fix, instead of just
     replaying; and it cannot be a simple unique index next to the existing one.
   - D. An `Idempotency-Key` request header stored with the delivery (the "real" fix for client
     retries). A new column, a unique index and replay-of-response semantics: a change of its own.
   - If B is chosen: add migration `0008`, the `409` scenario, and rewrite the requirement "Every
     replay request creates its own delivery".
5. **Response and link to the origin.**
   - A. `201` with the new delivery (`DeliveryRead`), no `Location` header, no link to an earlier
     delivery beyond `event_id` + `is_replay` — **recommended**. It follows the API convention
     ("`POST` creates: `201` + resource", `docs/api.md`); the resource that was created is the
     delivery, and its `status: pending` already says the sending has not happened yet. No other
     create route sends `Location`.
   - B. `202 Accepted` with `{ "delivery_id": … }`, mirroring ingest. Emphasises "queued, not
     sent", but invents a second response shape for the same resource and makes the client do a
     `GET` for what the server already has.
   - C. As A plus a nullable `replay_of_delivery_id` column (and an optional `delivery_id` in the
     request). Explicit lineage for a UI, but a migration and a concept ("replay of a delivery")
     that the route (`/events/{id}/replay`) does not have; possible future change together with
     `POST /deliveries/{id}/replay`.
