## Context

- `app/events/service.py:store_event` already stores an event and its deliveries in one transaction.
  The demo route reuses it, so a scenario is a normal event from there on.
- The worker sends `X-Webhook-Observatory-Attempt`, so a receiver can fail the first attempts without
  keeping state.
- The SSRF guard checks every destination. On the public host the receivers have a public URL and pass
  it. Nothing in the guard changes.
- Uvicorn runs with `--no-proxy-headers`. Behind a hosting proxy `request.client` is the proxy, so every
  visitor has the same address.
- The free web service sleeps when idle. Every wake-up starts the container again.

## Goals / Non-Goals

**Goals:** a live demo of the real pipeline; nothing a visitor writes is stored; bounded storage and
load; no effect at all when the mode is off.

**Non-Goals:** general rate limiting, several API replicas, protection from a distributed attack.

## Decisions

### D1. Activation

`create_app` includes the demo router and the rate-limit middleware only when `settings.demo_mode` is
true. `DEMO_MODE=true` requires `READONLY_API_KEY`: without it, the only key left to share would be the
admin one.

### D2. Seed: deterministic ids

Every demo row has a fixed id, `uuid5(DEMO_NAMESPACE, name)`, and is written with
`ON CONFLICT DO NOTHING`. No lookups and no "already seeded" flag.

- **Resources**: the project, the endpoints, the destinations and their links. Destination URLs are the
  exception: `DO UPDATE SET url`, so a changed `PUBLIC_BASE_URL` takes effect on restart.
- **Ingest tokens**: generated with `generate_token`, hashed and discarded. Nobody knows them, so
  `/ingest/...` is closed for the demo endpoints.
- **History**: for each *completed* hour of the window, 1 to 4 events whose number, scenario and times
  come from `random.Random(<hour>)`. The same hour always gives the same rows. After a long sleep, the
  next start fills the gap and nothing else. Deliveries are terminal, so the worker never sends them.
- **Window**: the last 7 days, or `RETENTION_DAYS` if that is shorter. Retention deletes what falls
  out of it.
- One event has a dead-lettered delivery and a later successful replay.

All in one transaction: a seed that fails leaves nothing half-done. `python -m app.demo.seed` refuses to
run unless `DEMO_MODE=true`, so it cannot write into a real instance by mistake.

Prototype: 417 events, 0.3 s on the first run and 0.3 s on the second, which inserted nothing.

### D3. `POST /demo/webhooks`

```python
class DemoWebhookCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scenario: DemoScenario        # success | recovers | dead_letter

class DemoWebhookAccepted(BaseModel):
    event_id: UUID
    scenario: DemoScenario
```

Public and outside `/api/v1`: the read-only key would add nothing, since it is public. Order of checks:
rate limit (`429`), size (`413`), validation (`422`), hourly cap (`429`), then store (`202`).

The payload is built from fixed templates with random ids and amounts. Headers are synthetic and
`source_ip` is `NULL`. If the demo endpoint is missing or not active, the answer is `503`.

### D4. Hourly cap: counted in PostgreSQL

```sql
SELECT count(*) FROM events
 WHERE endpoint_id = ANY(:demo_endpoint_ids)
   AND received_at >= date_trunc('hour', now())
```

Only the current hour is read: in `EXPLAIN` on 200,000 events PostgreSQL uses
`ix_events_received_at_id` and filters by endpoint (under 0.1 ms). It survives restarts, which a counter in memory would
not. The seed only writes completed hours, so only visitors count. The check and the insert are separate
statements: requests at the same instant can exceed the cap by a few events. That is acceptable for a
cap that protects storage, and not worth a lock.

### D5. Per-client limit: fixed window in memory

| Bucket | Limit | Applies to |
|---|---|---|
| `demo_webhooks` | 10 per minute | `POST /demo/webhooks` |
| `general` | 240 per minute | Every other path |
| none | — | `GET /health`, `POST /demo/receivers/*`, CORS preflights |

- The busiest screen of the frontend polls every 2 s, plus a few background queries: about 60 requests
  per minute per tab, so 240 leaves room for several tabs or an office behind one address.
- `/health` is called by the hosting platform, and the receivers by our own worker.
- The counters are cleared when the minute changes and hold at most 10,000 addresses; further ones share
  a single bucket. Memory cannot grow with the number of addresses.
- IPv6 addresses are grouped by `/64`, since one user usually has a whole one.
- One API process only. Several replicas would need a shared store. ADR-0016 says so.
- A pure ASGI middleware, inside `CORSMiddleware`, so the browser can read the `429`. It answers through
  `problem_response`: an exception raised in a middleware would not reach the handlers.
- `Retry-After` is added to the exposed CORS headers in demo mode.

### D6. Client address

`CLIENT_IP_HEADER` (empty by default) names one header. Empty, absent, repeated or not an IP address:
the TCP peer is used. The address is used only as a counter key; it is not stored or logged.

Why not Uvicorn's `--proxy-headers --forwarded-allow-ips '*'`: it takes the first value of
`X-Forwarded-For`, which the client writes. Tested: a request with `X-Forwarded-For: 6.6.6.6` was
recorded as coming from `6.6.6.6`.

On Render the planned value is `CF-Connecting-IP`. That Render's edge overwrites a copy sent by the
client is an assumption, so the deployment checklist tests it. If it fails, the per-client limit can be
bypassed, but the hourly cap still holds.

### D7. Receivers

| Scenario | Answer |
|---|---|
| `success` | `200` |
| `recovers` | `503` while `X-Webhook-Observatory-Attempt` < 3, then `200` |
| `dead_letter` | always `503` |

They do not read the body, use the database or log anything beyond the access record. Destinations:
`max_attempts` 5, 5 and 3. With the default `RETRY_BASE_DELAY_SECONDS=5`, retries come after about 5 and
10 seconds.

### D8. Launcher `python -m app.demo`

1. `alembic upgrade head`, then the seed. If either fails, exit with its status.
2. Start two child processes: Uvicorn (`--host 0.0.0.0 --port $PORT --no-proxy-headers --ws none`) and
   `python -m app.worker`.
3. On `SIGTERM` or `SIGINT`, forward it to both and wait for them.
4. If either one exits, stop the other and exit with a non-zero status, so the platform restarts the
   container. Otherwise the worker could die while `/health` stays green.

Python instead of a shell script: it can be tested with pytest. `PORT` is a setting (default `8000`)
used only here. The image does not change: the demo overrides its command.

Prototype: 96 MB (API) plus 88 MB (worker).

### D9. OpenAPI

In demo mode the document includes the demo routes and declares `429` on every operation subject to a
limit. With the mode off, the document is identical to today's.

## Transactions and failure behavior

- Seed: one transaction.
- Scenario: the cap check reads and releases; `store_event` then commits the event and its delivery
  together, as for any ingest. No HTTP call happens inside a transaction.
- Container stopped in the middle of an attempt: the lease expires and the next start recovers it
  (ADR-0008). Nothing new is needed.

## Risks / Trade-offs

- [A bot keeps the instance awake, the worker keeps polling, and the database quota runs out] → accepted;
  no data is lost, and the README has a recording as a fallback.
- [The worker's calls to the receivers count as incoming traffic and delay the sleep] → only while there
  are deliveries, and these are capped.
- [A restart resets the per-client counters] → the hourly cap does not depend on them.
- [Synthetic history could be taken for real traffic] → the project description says that it is
  generated.

## Local check

`APP_ENV=local DEMO_MODE=true PUBLIC_BASE_URL=http://127.0.0.1:8000 ALLOW_PRIVATE_DESTINATIONS=true
ALLOWED_DESTINATION_PORTS=80,443,8000`, running `python -m app.demo` in the runtime image. API and
worker share the container, so the loopback URL works for both.
