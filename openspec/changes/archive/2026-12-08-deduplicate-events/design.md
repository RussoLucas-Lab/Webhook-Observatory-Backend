## Context

`POST /ingest/{token}` stores every request it accepts as a new event and queues one delivery per
linked destination. Providers resend an event when they are not sure it arrived, so the same event
can be stored and forwarded twice. This change lets an endpoint name the header in which the
provider sends its own event id, and makes the second request with a known id a no-op that is
answered with the id of the event already stored.

What exists today, checked against the code:

- `app/events/ingest.py::ingest` runs in three steps:
  1. `service.lookup_active_endpoint(session, hash_token(token))` — a first, read-only transaction
     (→ `404`). It ends before the body is read.
  2. `_read_body(request, limit)` (→ `413`). No transaction is open while waiting for the sender.
  3. `service.store_event(session, event, request.headers.raw)` — a second transaction:
     `SELECT status, signature_secret_encrypted, signature_header … FOR SHARE` on the endpoint row;
     status check (→ `404`); signature check (→ `401` / `500`); `session.add(event)` + `flush()`
     (the ORM `INSERT`, which returns `received_at`); `INSERT … SELECT` of the deliveries; `COMMIT`.
     The share lock conflicts with the `FOR UPDATE` that `PATCH` and revoke take
     (`app/endpoints/service.py::_get_for_update`), which is what makes "a settings change applies
     once the `PATCH` has returned" true.
- `ingest.py` returns `IngestAccepted` (`event_id`, `status: "accepted"`, `received_at`) with the
  route's fixed `status_code=202`.
- `app/events/redaction.py::filter_headers` joins repeated headers with `, `, so the stored
  `headers` dict cannot tell "sent once" from "sent twice". `is_sensitive(name)` is the single
  definition of a sensitive header name.
- `app/endpoints/schemas.py` has `SignatureHeader` (1–100 characters, HTTP token pattern);
  `EndpointUpdate._not_null` rejects an explicit `null` for `name`, `status`, `signature_header`;
  `service.update` applies a generic diff over `model_dump(exclude_unset=True)`.
- `app/destinations/router.py` shows the existing pattern for a `422` that only the service can
  detect: raise `RequestValidationError([{"type": "value_error", "loc": ("body", "url"), "msg": …}])`.
- `app/deliveries/models.py` already has a unique partial index
  (`uq_deliveries_event_id_destination_id … postgresql_where=text("NOT is_replay")`), so Alembic
  autogenerate and the naming style are known.
- `events` has no `external_event_id` and `ingest_endpoints` no `event_id_header`.
  `docs/data-model.md` names both as "added by `deduplicate-events`". Latest migration is `0008`.
- Events are never updated or deleted today (`add-retention` is not started). The worker does not
  forward the sender's headers, and replay only inserts a delivery row.

Constraints: PostgreSQL is the only stateful dependency (ADR-0001), so the "have I seen this id?"
memory lives in the `events` table, not in a cache; delivery is at-least-once (ADR-0002) and stays
so; the body is stored byte-exact (ADR-0004); unknown / disabled / revoked tokens get an identical
`404`; never log or return tokens, signatures or payloads (`CLAUDE.md` §8); never hold a transaction
open while waiting on someone else; config only via `app/config.py`; no new dependency.

## Goals / Non-Goals

**Goals:**
- On an endpoint with `event_id_header`, a provider's retry of an event already stored creates
  nothing and is answered `200` with the existing event's id.
- Exactly one event (and one set of deliveries) per `(endpoint, id)`, under any concurrency,
  guaranteed by the database.
- Deduplication never loses a webhook: whenever the id is unusable, the request is stored.
- Endpoints without the setting behave exactly as today.
- A request that is not authentic learns nothing about which ids are known.
- The id extraction is a pure function that can be unit-tested without a database or HTTP.
- No new setting, dependency or service; one small migration.

**Non-Goals:**
- Body-hash deduplication, ids from the body or query string, a deduplication time window.
- Any change to deliveries, the worker or replay; exactly-once delivery.
- Counting or listing duplicates, a duplicate metric, forwarding the provider's id to destinations.
  All noted as possible future changes in the proposal.

## Decisions

### D1. Schema and migration `0009`

```python
# app/endpoints/models.py
event_id_header: Mapped[str | None] = mapped_column(String(100))        # null = no deduplication

# app/events/models.py
external_event_id: Mapped[str | None] = mapped_column(String(255))
__table_args__ = (
    ...,
    CheckConstraint("external_event_id <> ''", name="external_event_id_not_empty"),
    Index(
        "uq_events_external_event_id_endpoint_id",
        external_event_id, endpoint_id,
        unique=True,
        postgresql_where=text("external_event_id IS NOT NULL"),
    ),
)
```

```sql
-- upgrade
ALTER TABLE ingest_endpoints ADD COLUMN event_id_header varchar(100);
ALTER TABLE events ADD COLUMN external_event_id varchar(255);
ALTER TABLE events ADD CONSTRAINT ck_events_external_event_id_not_empty
    CHECK (external_event_id <> '');
CREATE UNIQUE INDEX uq_events_external_event_id_endpoint_id
    ON events (external_event_id, endpoint_id)
    WHERE external_event_id IS NOT NULL;
-- downgrade: drop the index, the constraint and both columns (the stored ids are lost)
```

- Column names and types are the ones `docs/data-model.md` already announces.
- `NULL` header means "no deduplication". No separate `dedup_enabled` flag: one column cannot
  disagree with itself.
- **What the unique index does.** A unique index is the only thing in the system that can say
  "these two rows must never both exist" and enforce it against transactions that cannot see each
  other. Application code can only check what is already committed (or its own writes); the index
  also sees rows that other transactions have inserted but not yet committed, and makes the second
  writer wait for the first one's outcome (D4).
- **Why the index is partial.** Not for correctness: in PostgreSQL a unique index treats `NULL`s as
  distinct, so many events with `NULL` would be allowed anyway. The `WHERE` keeps events without an
  id out of the index completely: the index holds only rows that can take part in deduplication, so
  it stays small, and an insert on an endpoint that does not deduplicate does not touch it. It also
  states the intent in the schema.
- **Why `(external_event_id, endpoint_id)` and not `(endpoint_id, external_event_id)`** as
  `docs/data-model.md` lists it. For uniqueness the order does not matter: both forbid the same
  pairs, and `ON CONFLICT` matches the index by its set of columns. For reading it does: a B-tree
  can be searched by its leading column(s). With the id first, the same index serves both the
  conflict check (both columns) and the list filter `?external_event_id=…` without `endpoint_id`
  (leading column only), so no second index is needed. Nothing needs "endpoint first": listing by
  endpoint has its own index. This is part of Open Question 8; the doc is corrected either way.
- **The check constraint** makes "an id is never empty" a property of the data, not of one code
  path. A check passes when its expression is `NULL`, so rows without an id are fine.
- Adding nullable columns is a metadata-only change. `CREATE UNIQUE INDEX` scans `events` once and
  blocks writes to it meanwhile; every existing row has `NULL`, so the index starts empty and the
  scan is short. (`CREATE INDEX CONCURRENTLY` avoids the write block but cannot run inside a
  transaction, which is how Alembic runs migrations; not needed at this size — noted as a possible
  future change.)
- No index on `ingest_endpoints.event_id_header`: it is read only with the row that ingest already
  fetches by primary key.

### D2. API shape of the setting

```python
# app/endpoints/schemas.py
EventIdHeader = Annotated[HeaderName, AfterValidator(_not_sensitive)]   # same pattern as SignatureHeader

class EndpointCreate(BaseModel):
    ...
    event_id_header: EventIdHeader | None = None

class EndpointUpdate(BaseModel):
    ...
    event_id_header: EventIdHeader | None = None     # null has a meaning here: clear it

class EndpointRead(BaseModel):
    ...
    event_id_header: str | None
```

- One flat member, like `signature_header`. Unlike `signature_header` it is nullable, and `null` is
  how deduplication is turned off, so it is **not** added to the `_not_null` validator. "Absent" and
  "null" are told apart with `model_fields_set`, as `signature_secret` already does; the generic
  diff in `service.update` handles it without special code (`None != "X-Event-Id"` is a change,
  `None != None` is not).
- **Sensitive names are refused** with the existing `redaction.is_sensitive`. If
  `event_id_header` were `X-Webhook-Token`, the stored `headers` would show `[REDACTED]` while
  `external_event_id` showed the value in clear, in every list response. One rule ("this header is
  secret") must not be undone by another setting. Reusing the function keeps the two definitions
  from drifting.
- **It must differ from `signature_header`** (case-insensitive). Otherwise the full signature would
  be stored as the id, defeating the truncation that `verify-signatures` introduced. The rule holds
  whether or not a secret is set: a secret can be added later without touching either header, and a
  rule that depends on a third member would need a check there too. A Pydantic `field_validator`
  on `event_id_header` (not a `model_validator`, whose error would not point at the member)
  covers create (both values are in the model, including the `X-Signature` default). On `PATCH` one
  of the two values may only exist in the database, so the service compares the values the row
  would have after the update, under the row lock it already holds, and raises a domain exception
  that the router turns into a `RequestValidationError` with `loc` `("body", "event_id_header")`
  (or `"signature_header"` when only that member was sent) — the `destinations` pattern. Open
  Question 10.
- No other name is refused (`Content-Length`, `Host`, `User-Agent`): a silly choice produces false
  duplicates only for the operator who made it and exposes nothing, the same stance
  `verify-signatures` took for `signature_header`.
- A revoked endpoint answers `409` to any `PATCH` before anything is looked at, as today.

### D3. What counts as an id: one pure function, "when in doubt, store"

New module `app/events/dedup.py` (pure, no I/O):

```python
MAX_EVENT_ID_LENGTH = 255

def external_event_id(header: str, raw_headers: Sequence[tuple[bytes, bytes]]) -> str | None:
    """The provider's event id, or None when the request has no usable one."""
    wanted = header.lower().encode()
    values = [value for name, value in raw_headers if name.lower() == wanted]
    if len(values) != 1:                       # absent or repeated
        return None
    value = values[0].decode("latin-1").strip(" \t")
    return value if 1 <= len(value) <= MAX_EVENT_ID_LENGTH else None
```

- It reads `request.headers.raw` (the pairs as received), like the signature check, not the stored
  `headers` dict: that one has repeats joined with `, ` and would make `evt_1, evt_2` look like one
  odd id.
- `latin-1` maps every byte to one character, which is how Starlette and `filter_headers` read
  headers, so the id equals what the operator sees among the stored headers. The server has
  already rejected CR, LF and NUL in header values, so the value is safe for a `varchar`.
- The id is compared exactly and is case-sensitive: providers' ids are opaque (`evt_1Nab…`,
  UUIDs, ULIDs), and folding case could merge two different events.
- **The asymmetry that drives every "unusable id" rule.** Deduplication can be wrong in two ways.
  A *missed* duplicate stores and forwards an event twice — which is exactly what happens today and
  what at-least-once delivery already tells destinations to expect (ADR-0002). A *false* duplicate
  answers `200` and drops a webhook that was never stored; nobody is told, and the provider will
  not send it again. The second is far worse for a tool whose job is to capture. So every ambiguous
  case falls on the "store it" side: no header, empty value, repeated header (which of the two is
  the id?), value too long for the column (truncating could merge two ids that share a prefix).
  Rejecting with `400` instead would also be a loss: providers retry `4xx` a few times and then give
  up. Open Questions 2 and 3.
- The reason an id was unusable (`repeated`, `too_long`) is logged at `INFO` with the endpoint id,
  so a misconfiguration is visible; `absent` is not logged (it is normal for many providers' test
  pings and would be noise).

### D4. Detecting the duplicate: `INSERT … ON CONFLICT DO NOTHING`, the index as arbiter

```sql
INSERT INTO events (id, endpoint_id, external_event_id, method, content_type, raw_body,
                    body_size, headers, query_params, source_ip)
VALUES (:id, :endpoint_id, :external_event_id, …)
ON CONFLICT (external_event_id, endpoint_id) WHERE external_event_id IS NOT NULL DO NOTHING
RETURNING id, received_at;

-- only when the INSERT returned no row:
SELECT id, received_at FROM events
WHERE endpoint_id = :endpoint_id AND external_event_id = :external_event_id;
```

In SQLAlchemy: `postgresql.insert(Event).values(…).on_conflict_do_nothing(index_elements=[…],
index_where=Event.external_event_id.is_not(None)).returning(Event.id, Event.received_at)`. It
replaces today's `session.add(event)` + `flush()` for every request: a row with a `NULL` id is not
in the partial index and can never conflict, so one statement serves both cases and there is no
second code path to test.

- **Why a `SELECT` before the `INSERT` cannot be the check.** Two requests with the same id arrive
  together. Both run `SELECT … WHERE external_event_id = 'evt_1'`; neither sees a row, because the
  other has not committed (under `READ COMMITTED` a statement only sees committed data). Both
  insert. Without a unique index there are now two events; with one, the second insert fails. So
  the index is needed anyway, and once it is there the earlier `SELECT` adds a round trip and
  decides nothing. This is the classic check-then-act race.
- **What `ON CONFLICT DO NOTHING` does under concurrency.** The second `INSERT` finds the first
  one's index entry, sees that its transaction is still open, and **waits**. If the first commits,
  the second inserts nothing and returns no row; if the first rolls back, the second inserts its
  own row. Either way exactly one row exists, and the loser knows from the empty `RETURNING`. The
  follow-up `SELECT` is a new statement, so under `READ COMMITTED` (PostgreSQL's default, which this
  project uses) it has a fresh snapshot and sees the row the winner just committed. That also means
  a `200` duplicate is only ever sent for an event that is durably stored.
- **Why not catch `IntegrityError`.** In PostgreSQL any error aborts the whole transaction: after a
  unique violation nothing else can run until a rollback, so the insert would have to be wrapped in
  a `SAVEPOINT` (`session.begin_nested()`), the failed `Event` expunged from the session, and the
  exception inspected to make sure it was *this* constraint and not, say, the body-size check.
  That is exceptions as control flow for an expected, frequent case, plus an `ERROR` line in the
  database log for every provider retry. `ON CONFLICT` names the one index whose conflict is
  expected; every other violation still raises.
- **Why not lock first** (`pg_advisory_xact_lock(hash(endpoint, id))` or `SELECT … FOR UPDATE` on
  some row, then `SELECT`, then `INSERT`). It works, but it re-implements with an extra statement
  and a hash what the unique index already does, and the index would still be needed as the
  guarantee if any other code path ever inserted events.
- **Why the conflict target is spelled out.** A bare `ON CONFLICT DO NOTHING` would swallow a
  conflict on *any* unique constraint, including a primary-key collision, and report it as a
  duplicate. With a partial index the target must repeat the index predicate so PostgreSQL can
  infer it.
- `docs/reliability.md` already describes this mechanism; the design confirms it.

### D5. Where the check runs, and the full order

```text
1. TX1 (read-only):  SELECT id, status … WHERE token_hash = :hash          → 404 unless active
   (transaction ends)
2. no transaction:   read the body with the size limit                     → 413
3. TX2:              SELECT status, signature_secret_encrypted, signature_header, event_id_header
                     FROM ingest_endpoints WHERE id = :id FOR SHARE
                       status <> 'active'                                  → ROLLBACK, 404
                       secret IS NOT NULL and signature not valid          → ROLLBACK, 401
                       secret cannot be decrypted                          → ROLLBACK, 500
                     external id := external_event_id(event_id_header, raw headers)   (D3; NULL if no header set)
                     INSERT event … ON CONFLICT DO NOTHING RETURNING id, received_at
                       no row returned:
                         SELECT id, received_at of the stored event
                         ROLLBACK (nothing was written)                    → 200 duplicate
                     INSERT deliveries … FOR SHARE OF d
                     COMMIT                                                → 202
```

Steps 1 and 2 do not change. Step 3 is today's `store_event` with one more column in the `SELECT`
it already runs, one in-memory function call, and the `INSERT` in its `ON CONFLICT` form.

- **Why duplicates are judged last (`404` → `413` → `401` → duplicate).** Saying "duplicate" tells
  the sender two things: this id is known, and here is the internal id of the event. Neither should
  be said to someone who has not proved they may post to the endpoint. If the duplicate check ran
  before the signature check, anyone holding only the URL of a signed endpoint could probe which
  provider ids have been received, and would get a success response for a request that was never
  authenticated. Run last, a request that fails any earlier check gets byte-for-byte the response
  it gets today, whatever id it carries. It also falls out naturally: the id has to be compared
  against the endpoint's events, and the insert is the comparison.
- **Why the id is read inside TX2**, not with the header filtering before it (where
  `docs/architecture.md` draws it). The header *name* is an endpoint setting, and settings are read
  under the share lock so that a `PATCH` that has returned applies to every event stored afterwards
  — the guarantee `verify-signatures` established for the signature settings. Reading the name in
  TX1 would reopen that window. The extraction is a few string operations: no I/O, nothing to wait
  for.
- **What is held while a duplicate waits.** The waiting transaction holds a share lock on the
  endpoint row and a pooled connection until the winner finishes. The winner is doing two inserts
  and a commit (milliseconds), so the wait is short, and requests with other ids do not wait at
  all. A `PATCH` or revoke of that endpoint queues behind both, as it already does behind any
  in-flight ingest. There is no lock cycle: the winner never waits for the loser.
- **Transaction boundary on a duplicate.** Nothing was written, so the transaction ends with a
  `ROLLBACK` (as the `404` and `401` paths do), which releases the share lock at once rather than
  when the request ends. No delivery statement runs.
- **If the stored event is gone** when the follow-up `SELECT` runs (possible only once
  `add-retention` deletes events): the insert is tried once more; a second miss is a `5xx`. Today
  events are never deleted, so this is one defensive branch with a comment pointing at
  `add-retention`, not a loop.

Service interface (sketch; the route stays thin):

```python
@dataclass(frozen=True)
class StoredEvent:
    id: UUID
    received_at: datetime
    duplicate: bool          # True: `id` is the event stored earlier, nothing was written

async def store_event(session, event: Event, raw_headers) -> StoredEvent | None
```

### D6. The duplicate response

```http
HTTP/1.1 200 OK
Content-Type: application/json

{ "event_id": "3f6c…", "status": "duplicate", "received_at": "2026-01-15T12:30:00Z" }
```

- **A success status, because the sender's goal is met.** The provider wants to know "do you have
  this event?" — and we do. Any `4xx` (for example `409 Conflict`) would be read by providers as a
  failed delivery: they would retry, alert, and some disable an endpoint after repeated failures.
- **`200`, not `202`.** `202 Accepted` means "taken in, processing will follow": true for a new
  event (deliveries were queued), false for a duplicate (nothing was queued by this request). The
  different status also lets a client or a test tell the two apart without parsing the body. It is
  what the roadmap, `docs/api.md` and `docs/reliability.md` say.
- **The same three members as the `202` body**, with `received_at` of the *stored* event. A sender
  parses one shape; the timestamp says when the original arrived, which is the useful fact when
  investigating a retry. `docs/reliability.md` shows only two members; this is Open Question 4.
- `ingest.py` keeps `status_code=202` as the route default and returns a `JSONResponse` with `200`
  for a duplicate. Schemas: `IngestAccepted` (unchanged) and a new `IngestDuplicate` with
  `status: Literal["duplicate"]`; the route's `responses` gains
  `200: {"model": IngestDuplicate, "description": "Repeated event id: nothing was stored."}` so the
  OpenAPI document shows both.
- **First one wins; bodies are not compared.** The provider's id *is* the identity of the event;
  that is the contract of the header. Comparing bodies would need either reading the stored
  `raw_body` on every duplicate or a stored hash, and then a rule for "same id, different bytes"
  that has no good answer (store both? then the id is not unique). Open Question 7.
- What the response reveals: the internal id and timestamp of one of the endpoint's own events, to
  a sender that passed every check — the same two values the original `202` gave.

### D7. Scope and lifetime of an id

- **Per endpoint.** An endpoint is one provider integration: one token, one secret, one id
  namespace. Two providers can perfectly well both number their events `1`, `2`, `3`;
  comparing across endpoints would create false duplicates, the expensive kind of error (D3). A
  wider scope would also let one endpoint's traffic change another's behaviour. Open Question 1.
- **For as long as the event is stored.** The index has no notion of time: while the row exists,
  its id is taken. Today that is forever. When `add-retention` deletes old events, their ids become
  free again, so the deduplication window becomes the retention period without any extra code — and
  that is a reasonable meaning: "we refuse a repeat while we can still show you the original". A
  shorter, separate window would need a time bucket in the index or a job that clears ids, for a
  case (a provider reusing ids) that well-behaved providers do not produce. Open Question 5.
- **Only committed events count.** A request that was rejected (`401`, `413`) or failed (`5xx`,
  rolled back) stored nothing, so the provider's retry of it is stored normally. This is the
  property that makes it safe for a provider to retry after an error.

### D8. When the setting changes

- **Set** on an endpoint that has events: earlier events have `NULL` and never match. If the
  provider later resends one of them, it is stored once more (now with its id) and only then
  deduplicated. Events are not back-filled from their stored headers: an event is immutable
  (`docs/domain.md` rule 1), and the stored header value may be a joined list.
- **Clear**: new events get `NULL`; nothing is deduplicated. Stored events keep their ids — they
  are history and remain searchable by `external_event_id`.
- **Change the name**: later requests are read through the new header. Ids stored under the old
  name stay in the same per-endpoint set, so an id that arrives in the new header and equals an old
  one is a duplicate. For one provider integration that is the right answer (the same id is the
  same event wherever it travels); the alternative is a second key column for a case that needs a
  provider to change its header *and* reuse ids. Open Question 6.
- **In flight**: judged by the setting at the moment of storing (D5).
- **Revoked endpoint**: `PATCH` is `409`; ingest answers `404`. Its events keep their ids.
- **`updated_at`** changes on a real set, change or clear, by the existing rule.

### D9. Events API: the id is visible and searchable

- `EventSummary` gains `external_event_id: str | None` (one more column in `_SUMMARY_COLUMNS`, so
  the detail gets it too). Without it the feature would be invisible: the operator could not see
  why a request was called a duplicate.
- `GET /api/v1/events?external_event_id=…`: exact, case-sensitive match, combined with AND with the
  other filters; 1–255 characters (`Query(min_length=1, max_length=255)`), otherwise `422`. It
  answers the question a provider's support ticket asks: "you say you sent `evt_123` — did we get
  it?". With the index order of D1 it is an index lookup with or without `endpoint_id`; an id can
  appear at most once per endpoint, so the result is tiny and pagination is trivial.
- Both are in `docs/api.md` / `docs/data-model.md` but not in the roadmap line, so they are Open
  Question 8 and can be dropped without touching the ingest behaviour.

### D10. Logging

| Event | Level | Fields |
|---|---|---|
| `ingest.duplicate` | `INFO` | `endpoint_id`, `event_id` (the stored event) |
| `ingest.event_id_unusable` | `INFO` | `endpoint_id`, `reason` (`repeated` \| `too_long`) |

Never logged: the token, the signature, the body (`CLAUDE.md` §8), and the provider's id itself — it
is not a secret, but it is sender-controlled text, and the stored event already holds it for anyone
who needs it. `INFO`, not `WARNING`: duplicates are normal provider behaviour. A counter belongs to
`add-metrics` (`webhook_events_received_total{result="duplicate"}` is already planned there).
Nothing else records a duplicate: no row, no counter column (Open Question 9).

### D11. Failure behaviour, case by case

| Situation | Result |
|---|---|
| Unknown / disabled / revoked token, any id | `404`, identical to today |
| Body over the limit, any id | `413`; the id is never looked at |
| Signed endpoint, missing or wrong signature, known id | `401`, identical to today |
| Endpoint without `event_id_header` | `202`, new event, id `NULL` (today's behaviour) |
| Header absent, empty, repeated or longer than 255 | `202`, new event, id `NULL` |
| First request with an id | `202`, event stored with the id, deliveries queued |
| Later request with the same id | `200` duplicate; no event, no delivery, stored event untouched |
| Same id, different body | `200` duplicate; the first body is kept |
| Same id on another endpoint | `202`; independent event |
| Two requests with the same id at once | one `202`, one `200` naming the same event; the second waits for the first's commit |
| The first of those fails (database error) | it gets `5xx` and stores nothing; the waiting one stores the event and gets `202` |
| Database error while inserting deliveries | as today: `5xx`, neither event nor deliveries stored; a retry is stored normally |
| Original event's delivery is `dead_letter`, provider resends | `200` duplicate, no new delivery; the way forward is a replay, as for any dead letter |
| `event_id_header` changed while the body was uploading | judged by the new setting |
| Replay of an event with an id | unchanged: a new delivery, never a duplicate |

### D12. One new ADR

`docs/decisions/0011-ingest-deduplication.md`: the key (`endpoint`, provider id from one configured
header), the unique partial index as the arbiter with `INSERT … ON CONFLICT DO NOTHING` (and why not
check-then-insert or catching the error), "when in doubt, store" for unusable ids, duplicates judged
last in the check order, `200` with the stored event's id, first one wins, ids live as long as their
event. ADR-0001 (PostgreSQL only) and ADR-0002 (at-least-once delivery) are applied, not changed:
this makes *ingest* idempotent per provider id; it does not make delivery exactly-once. The ADR is
written once the Open Questions are answered, so it records the decisions actually taken.

## Risks / Trade-offs

- [A provider that reuses an id for a genuinely different event loses the second one: it is answered
  `200` and not stored] → inherent in trusting the id; the operator opts in per endpoint and can
  clear the setting. A warning when the body differs is a possible future change (Open Question 7).
- [A misconfigured `event_id_header` that names a header with few distinct values (`Content-Type`,
  `User-Agent`) silently swallows almost every event after the first] → the name is the operator's
  choice and is shown in the endpoint; every swallowed request leaves an `ingest.duplicate` log
  line and gets `200` with the same `event_id`, which is visible at once in a demo. Not blocked by
  a list of names, which could never be complete.
- [A duplicate of an event whose delivery dead-lettered does not trigger a new delivery] → by
  design: the event exists, and replay is the tool for sending it again (`docs/domain.md` rule 8).
  Documented in `docs/reliability.md`.
- [Enabling the setting does not deduplicate against events stored before it] → they have no id;
  back-filling would rewrite immutable events from possibly joined header values. One extra copy
  per old event at most.
- [A sender holding the token (and the secret, if set) can pre-register an id so that the provider's
  real event with that id is dropped] → such a sender can already post arbitrary events; this adds
  no capability to anyone outside. Signature verification is the protection, and it runs first.
- [Ids are remembered forever today, so the index grows with the table] → one small entry per
  event that has an id; `add-retention` bounds it.
- [A duplicate waits on the first request's transaction while holding a pooled connection] → the
  wait is one short transaction; only requests with the *same* id wait. Many simultaneous retries
  of one id could briefly hold several connections; the pool limit and the statement finishing in
  milliseconds bound it. Rate limiting is `add-rate-limiting`.
- [The follow-up `SELECT` relies on `READ COMMITTED`] → it is PostgreSQL's default and nothing in
  the project changes it; a comment at the query says so, and the "duplicate waits for the first
  request to commit" test would fail under a stricter level.
- [`store_event` moves from an ORM `session.add` to a Core `INSERT … RETURNING`] → the columns are
  listed by hand once; the existing ingest tests (byte-exact body, headers, query, IP) cover every
  column.
- [Endpoint and event responses each gain a member: a client asserting the exact key set breaks] →
  additive; the frontend follows the OpenAPI document. The spec scenarios that list exact keys are
  updated in this change.
- [`downgrade` of migration `0009` drops the stored ids] → acceptable for a rollback of a
  just-deployed change; noted in the migration docstring.
- [Concurrency tests can be flaky if they rely on timing] → the deterministic test holds an
  uncommitted insert on a second connection (the technique of
  `test_ingest_waits_for_an_uncommitted_revoke`) and asserts that the request is still pending
  before committing; the "10 at once" test asserts only the outcome, which is the same for every
  interleaving.

## Migration Plan

1. Deploy the code with migration `0009` (`alembic upgrade head`). Additive nullable columns and an
   index that starts empty: the old code keeps working against the new schema, so the order of
   "migrate" and "restart" does not matter.
2. Nothing changes for existing endpoints (`event_id_header` is `NULL`).
3. To turn it on for an endpoint: `PATCH /api/v1/endpoints/{id}` with `event_id_header`.
4. Rollback: deploy the previous code (it ignores the columns; rows it writes have `NULL`).
   `alembic downgrade -1` is optional and discards the stored ids.

## Open Questions

**Resolved 2026-12-08:** the developer approved the recommended option for all ten questions.

Each has a recommendation; specs and tasks assume the recommended option. Task 1.1 confirms them
with the developer before any code is written.

1. **Within which set of events is an id unique?**
   - A. Per endpoint: unique on `(endpoint, id)` — **recommended**. An endpoint is one provider
     integration and one id namespace; it is what `docs/reliability.md` and `docs/data-model.md`
     describe. Two endpoints fed by the same provider each store their copy.
   - B. Per project. Catches a provider configured to post the same events to two endpoints of one
     project, but two unrelated providers in a project can collide (`1`, `2`, …), and a false
     duplicate loses an event. Needs `project_id` copied onto `events`.
   - C. Global. Simplest index, but any two tenants' ids collide and one endpoint could be used to
     probe or block another's ids.
   - If B or C is chosen: the index, the requirement "Event ids are unique per endpoint" and D7
     change.
2. **A request arrives on a deduplicating endpoint without the header, or with an empty value.**
   - A. Store it as a new event without an id, `202` — **recommended**. Not every request of a
     provider carries the id (test pings, older event types); a capture tool should keep it. Cost:
     such requests are never deduplicated, and a typo in the header name silently means "no
     deduplication at all" (visible: every event shows `external_event_id` `null`).
   - B. Reject with `400` problem+json ("event id header required"). Makes a misconfiguration loud,
     but loses real webhooks: providers retry a `4xx` a few times and give up, and nothing was
     stored to replay.
   - C. A second setting, `event_id_required: true|false`, choosing between A and B per endpoint.
     Most flexible, one more column and member, and more states to test.
   - If B or C is chosen: the requirement "The provider's event id is read from the endpoint's
     event id header" and its three "stored without an id" scenarios change, and `400` joins the
     ingest responses.
3. **The header is repeated, or its value is longer than 255 characters.**
   - A. Treat it as "no usable id": store without deduplication, `202`, log the reason —
     **recommended**. Consistent with question 2 and with "a false duplicate is worse than a missed
     one": with two values we do not know which is the id, and a truncated long value could equal
     another event's prefix.
   - B. Reject with `400`. Symmetric with `verify-signatures`, which rejects a repeated signature
     header — but there a wrong guess would accept a forgery, while here a wrong guess only costs
     an extra copy, so the safe side is the opposite one.
   - C. Repeated: use the first value. Too long: store the SHA-256 of the value as the id.
     Deduplicates more, but "first" differs between proxies, and a hashed id cannot be searched or
     recognised by the operator.
4. **What exactly is the duplicate response?**
   - A. `200` with `{"event_id", "status": "duplicate", "received_at"}`, where `received_at` is the
     stored event's — **recommended**. Same three members as the `202` body, so senders and tests
     parse one shape; the status code and `status` tell them apart.
   - B. `200` with only `{"status": "duplicate", "event_id"}`, exactly as `docs/reliability.md`
     shows it. Smaller; a client that reads `received_at` from every ingest response must special-
     case it.
   - C. `202` with the three members and `status` `duplicate`. A sender that only looks at the
     status code sees no difference at all (some integrations assert `202`), but `202` promises
     processing that will not happen, and it contradicts the roadmap.
   - D. `409 Conflict` problem+json carrying the existing id. Semantically tidy, but providers treat
     `4xx` as a failed delivery and keep retrying or disable the webhook.
   - If B is chosen: one requirement sentence and the `IngestDuplicate` model change. If C or D:
     every `200` in the specs and docs changes.
5. **For how long is an id remembered?**
   - A. As long as its event is stored: forever today, the retention period once `add-retention`
     exists — **recommended**. No clock, no job, nothing to configure; it is exactly what a unique
     index gives.
   - B. A per-endpoint window (`event_id_ttl_seconds`): after it, the same id is a new event. Guards
     against providers that reuse ids, but uniqueness can then no longer be a plain unique index (it
     needs a time bucket in the key, which misses duplicates across a bucket boundary, or a job that
     clears old ids), plus a new setting and member.
   - C. One global window from `app/config.py` (for example 7 days). Same mechanism problem as B
     with less flexibility.
   - If B or C is chosen: the index design (D1), D4 and the requirement "An id is remembered for as
     long as its event is stored" change substantially; this would be better as its own change.
6. **`event_id_header` is changed or cleared on an endpoint that already has events.**
   - A. Stored events keep their ids; ids from old and new header names share one set per endpoint;
     clearing turns deduplication off and setting it again resumes against the whole history —
     **recommended**. Events stay immutable and nothing has to be migrated. Edge: after a change
     of header name, an id in the new header that equals an old one is called a duplicate.
   - B. Make the header name part of the key (a second column `external_event_id_header`, unique on
     the three). Ids from different headers can never collide, at the price of a column, a wider
     index and a filter that has to say which header.
   - C. Wipe `external_event_id` of the endpoint's events when the setting changes. A clean slate,
     but it rewrites stored events (breaking "an accepted event is immutable"), makes one `PATCH`
     an unbounded `UPDATE`, and loses the searchable id.
   - D. Refuse the change (`409`) while the endpoint has events with ids. Avoids the edge entirely
     but leaves a typo in the header name unfixable without creating a new endpoint.
7. **A duplicate arrives with a body different from the stored one.**
   - A. First one wins, bodies are not compared, nothing extra is recorded — **recommended**. The
     id is the identity; no read of `raw_body` and no hash on the hot path.
   - B. Same, plus compare sizes (or a stored SHA-256 of the body) and log
     `ingest.duplicate_body_differs` at `WARNING`. Gives the operator a signal that a provider
     reuses ids; costs a column (or a read of the stored body) and one more log event. A good
     follow-up change.
   - C. Treat "same id, different body" as a new event. Then the id is not unique any more and the
     partial unique index cannot be used as designed.
8. **Is the provider's id exposed in the events API, and how is the index ordered?**
   - A. `external_event_id` in the event summary and detail, an exact-match `external_event_id`
     filter on `GET /api/v1/events`, and the unique index as `(external_event_id, endpoint_id)` so
     that it also serves the filter — **recommended**. It is what `docs/api.md` pre-announces, and
     without the member the operator cannot see what made a request a duplicate. Cost: two `events`
     requirements with exact key sets are modified (frontend contract), and the index column order
     differs from `docs/data-model.md` (which is corrected).
   - B. The member only, no filter; index as documented, `(endpoint_id, external_event_id)`.
     Smaller; "did we receive `evt_123`?" then needs paging through the list.
   - C. Neither: the id is stored but only visible among the event's `headers`. Smallest, and
     closest to the roadmap line, but the stored column is then invisible and untestable through
     the API except via the duplicate response.
   - If B or C is chosen: drop the `events` delta spec (C) or its "List events" requirement (B),
     D9 and task group 8.
9. **What does the operator see of duplicates?**
   - A. One `INFO` log line per duplicate (endpoint id, stored event id); nothing is stored —
     **recommended**. Smallest; the stored event stays immutable; a counter comes with
     `add-metrics`.
   - B. A, plus `events.duplicate_count` and `last_duplicate_at`, shown in the event detail. Answers
     "how many times did the provider retry this?" in the UI, but every duplicate becomes an
     `UPDATE` of the event row (write contention on a hot row, and an event that changes after it
     was accepted).
   - C. Store each duplicate as a row (its own table, or an event flagged `duplicate_of`) without
     deliveries. The best debugging view and the original bodies can be compared, but it stores
     what the feature exists to avoid storing, and everything that reads events (lists, replay,
     retention) needs a rule for it.
10. **Which header names may not be used as `event_id_header`?**
    - A. Refuse (`422`) names that the redaction rules treat as sensitive, and the endpoint's own
      `signature_header` — **recommended**. Both would copy into `external_event_id` a value that
      another rule deliberately keeps out of stored events. Cost: a cross-member check that needs
      the stored row on `PATCH`, and a provider whose id header happens to contain `token` or
      `session` in its name cannot be deduplicated.
    - B. Allow any HTTP token, and store `external_event_id` as a SHA-256 of the value when the name
      is sensitive or is the signature header. Nothing is refused, but the id shown to the operator
      is then not the provider's id, and the filter stops being useful for those endpoints.
    - C. Allow any HTTP token with no special handling. Simplest, and a real leak: a redacted
      header's value, or a full signature, would be returned in clear by the event list.
