## Why

Webhook providers deliver at least once: when they do not see a `2xx` in time (a slow response, a
dropped connection, a deploy on our side) they send the same event again. Today every accepted
request becomes a new event and a new delivery to every linked destination, so one provider retry
turns into two stored events and two forwards of the same thing. Most providers put a stable event
id in a header (`Webhook-Id`, `X-GitHub-Delivery`, `X-Event-Id`, …) precisely so a receiver can
recognise the repeat. `docs/product.md` lists "optional deduplication by provider event ID header"
as a V1 feature, and `docs/reliability.md`, `docs/data-model.md`, `docs/api.md` and
`docs/architecture.md` already describe it as arriving with this change.

Name and scope are taken as-is from `docs/roadmap.md`: a per-endpoint `event_id_header`, a partial
unique index, and a `200` duplicate response carrying the id of the event already stored. Two small
additions come from the other docs, not from the roadmap line, and are called out as an Open
Question so they can be dropped: showing `external_event_id` on events and filtering the event list
by it (`docs/api.md`: "the `external_event_id` filter arrives with `deduplicate-events`").

## What Changes

- **One new setting on an ingest endpoint**, accepted on create and on `PATCH`: `event_id_header`,
  the name of the request header that carries the provider's event id. Optional, `null` by default
  (deduplication off). `"event_id_header": null` on `PATCH` turns it off again.
- **One new member in every endpoint response**: `event_id_header` (string or `null`).
- **Events remember the provider's id.** When the endpoint has an `event_id_header` and the request
  carries a usable value in it, that value is stored with the event as `external_event_id`.
- **A repeated id is not stored again.** A request whose id equals the `external_event_id` of an
  event already stored for the same endpoint creates no event and no delivery. It is answered `200`
  with `{"event_id": <the existing event>, "status": "duplicate", "received_at": <its timestamp>}`,
  so a provider's retry gets a success and stops retrying.
- **Exactly one event under concurrency.** Any number of simultaneous requests with the same id on
  the same endpoint produce one stored event, one set of deliveries, one `202` and `200` duplicate
  for all the others. The database's unique index decides, not a lookup done beforehand.
- **Uniqueness is per endpoint.** The same id on two endpoints is two events.
- **When in doubt, store.** A request without the header, with an empty value, with the header
  repeated, or with a value longer than 255 characters is stored as an ordinary new event without
  an id (`202`), never rejected. A missed duplicate costs one extra delivery, which at-least-once
  delivery already allows; a wrongly detected duplicate would silently lose a webhook.
- **Fixed check order, duplicates last**: unknown / disabled / revoked token → `404`; size limit →
  `413`; signature → `401`; only then the duplicate check. A request that is not authentic is never
  told whether an id is already known.
- **Endpoints without `event_id_header` behave exactly as today**: every accepted request is a new
  event, whatever headers it carries.
- **Header names that would leak are refused** (`422`): a name that the redaction rules treat as
  sensitive (its value would be stored in clear as the id), and the endpoint's own
  `signature_header` (the full signature would be stored as the id).
- **Events API**: `external_event_id` (string or `null`) is added to the event summary and detail,
  and `GET /api/v1/events` accepts an exact-match `external_event_id` filter.
- **One migration** (`0009`): `ingest_endpoints.event_id_header varchar(100) NULL`,
  `events.external_event_id varchar(255) NULL` with a "not empty" check, and a unique partial index
  on `events (external_event_id, endpoint_id) WHERE external_event_id IS NOT NULL`. Existing
  endpoints and events get `NULL`, so nothing changes for them.
- **No breaking change for senders.** For API clients, endpoint and event responses each gain one
  member; a client that checks the exact key set must be updated (the frontend reads the OpenAPI
  contract).

Ten decisions with real trade-offs are listed as Open Questions in `design.md`, each with options
and a recommendation. Specs and tasks assume the recommended options; nothing is implemented until
the developer confirms them.

Non-goals (explicitly out of scope):

- Deduplication by body similarity or body hash, and ids taken from the body (JSON path) or from
  the query string. Not every provider sends a unique id header; those endpoints simply do not use
  this feature.
- A time window after which an id may be seen again. An id is remembered for as long as its event
  is stored; `add-retention` (roadmap) will make that "for the retention period".
- Any change to deliveries, the worker or replay. Delivery stays at-least-once (ADR-0002) and
  destinations still deduplicate with `Idempotency-Key`. A replay is a new delivery of a stored
  event, not a new event, so it is never a duplicate.
- Protection against a captured request being sent again on purpose. Deduplication absorbs an exact
  resend only when the sender keeps the same id; timestamp tolerance belongs to
  `support-provider-signatures`.
- Possible future changes noted, not done here: counting duplicates per event
  (`duplicate_count`, `last_duplicate_at`) or listing them; a `result="duplicate"` metric (with
  `add-metrics`); warning when a duplicate arrives with a different body; forwarding the provider's
  id to destinations in an `X-Webhook-Observatory-External-Event-Id` header; an id extracted from
  the JSON body; a per-endpoint deduplication window; building the index `CONCURRENTLY`.

## Capabilities

### New Capabilities
- `event-deduplication`: how an ingest request is recognised as a repeat of a stored event — where
  the id is read from, what counts as a usable id, per-endpoint scope, the `200` duplicate
  response, no new event and no deliveries, exactly one event under concurrency, the place of the
  check after the `404` / `413` / `401` checks, how long an id is remembered, what happens when the
  setting changes, and what is never exposed.

### Modified Capabilities
- `ingest-endpoints`: the endpoint representation gains `event_id_header`; create and `PATCH`
  accept it (`null` clears it); a new requirement validates it (HTTP token, not a sensitive name,
  not the signature header).
- `event-capture`: "every accepted request creates a new event" now holds only for requests that
  are not duplicates; a duplicate is answered as defined by `event-deduplication`.
- `events`: the event summary (and therefore the detail) gains `external_event_id`; the event list
  accepts an `external_event_id` filter.

## Impact

- Code: `app/endpoints/models.py` (one column), `app/endpoints/schemas.py` (request and response
  member, validation), `app/endpoints/service.py` and `app/endpoints/router.py` (the two-header
  rule, `422`); `app/events/models.py` (column, check, index); new `app/events/dedup.py` (pure
  function that reads the id from the raw headers); `app/events/service.py` (`store_event` inserts
  with `ON CONFLICT DO NOTHING` and reports a duplicate; list filter; summary column),
  `app/events/ingest.py` (`200` response, OpenAPI), `app/events/schemas.py` (duplicate response
  model, `external_event_id` member and filter). Nothing under `app/worker/`, `app/deliveries/` or
  `app/destinations/`. No new setting in `app/config.py`.
- Database: migration `0009` — two nullable columns, one check constraint, one unique partial
  index. No new table or enum.
- API: one request member and one response member on the endpoint routes; one response member and
  one query parameter on the event routes; `200` on `POST /ingest/{token}`. No new route.
- Infra: none. No new dependency, service or environment variable.
- Tests: unit tests for the id extraction; integration tests for the endpoint setting (validation,
  update, forbidden names), for ingest (stored id, duplicate response, nothing stored, order with
  `404` / `413` / `401`, per-endpoint scope, settings changes, concurrency with a held transaction
  and with simultaneous requests) and for the events API (member, filter).
- Docs: `docs/roadmap.md` (🟨 now, ✅ on archive); `docs/api.md` (ingest `200`, endpoint member,
  event member and filter, drop the three "arrives with `deduplicate-events`" sentences);
  `docs/data-model.md` (columns are now real, index column order, check); `docs/reliability.md`
  § Ingest idempotency (exact rules as implemented); `docs/architecture.md` (ingest sequence: the
  id is read inside the storing transaction, the duplicate branch happens instead of the inserts);
  `docs/security.md` (the id is untrusted sender data, forbidden header names, duplicates are
  reported only to authentic requests); `docs/domain.md` (a duplicate is not an event);
  `docs/observability.md` (`ingest.duplicate` log event); `docs/testing.md` and `README.md` if a
  listed case changes; `scripts/v1_demo.py` only if the developer wants the demo to show a
  duplicate. ADR-0001, ADR-0002 and ADR-0004 are respected unchanged; one new ADR is proposed for
  the deduplication rules (`docs/decisions/0011-ingest-deduplication.md`).
