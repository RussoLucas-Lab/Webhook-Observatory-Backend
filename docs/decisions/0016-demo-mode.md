# ADR-0016: Demo mode

- **Status:** accepted
- **Date:** 2026-12-15
- **Related change:** `openspec/changes/archive/2026-12-15-add-demo-mode`

## Context

A public instance has to show retries and dead letters to people who have no key that can write.
Handing out an ingest token would let them fill the database, show what they send to everybody else,
and forward it to a third party. The free hosting plan also has no background workers, and puts a
proxy in front of the service.

## Options considered

1. **A published ingest token**: nothing to build, with all the problems above.
2. **Fixed scenarios whose payloads the server writes**: visitors choose, they do not write.

For the destinations: httpbin.org, or receivers inside this API (only these can "fail twice, then
work", and they depend on nobody). For the processes: the worker inside the API everywhere, or one
launcher used only by the demo.

## Decision

- `DEMO_MODE`, off by default and requiring `READONLY_API_KEY`. Off: no route and no behavior added.
- `POST /demo/webhooks` takes a scenario name; the event then goes through the real queue and worker.
  Receivers under `/demo/receivers/` decide from the attempt number, so they keep no state.
- History is seeded with ids derived from names and hours, written with `ON CONFLICT DO NOTHING`.
- Limits: per client address in memory (fixed window of a minute), and a cap of 60 demo webhooks per
  hour counted in PostgreSQL.
- The client address is the TCP peer, or the one header named by `CLIENT_IP_HEADER`. Uvicorn's
  `--proxy-headers` is not used: it believes `X-Forwarded-For`, which the client writes.
- `python -m app.demo` supervises the API and the worker as two processes in one container.
  `compose.yaml` keeps two services.

## Consequences

- ➕ Nothing a visitor writes is stored, and storage is bounded. No database change.
- ➕ This makes it safe to publish the read-only key of ADR-0015.
- ➖ One API process only: several replicas would need a shared store for the counters.
- ➖ A restart resets the per-client counters. The hourly cap does not depend on them.
- ➖ If the proxy lets a client set the configured header, the per-client limit can be bypassed.
  The [deployment checklist](../deployment.md) tests it.
- ➖ Somebody determined can still use up the free quotas; the demo is then down until they reset.
- ➖ The API and the worker cannot be scaled or restarted separately in the demo.
- Revisit for a real deployment: rate limiting on ingest (`add-rate-limiting`) is a different need.
