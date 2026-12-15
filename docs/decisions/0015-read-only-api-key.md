# ADR-0015: Optional read-only API key

- **Status:** accepted
- **Date:** 2026-12-15
- **Related change:** `openspec/changes/add-read-only-access`

## Context

A public demo needs visitors to look around, so its key has to be public. The only credential of
ADR-0003 can do everything, including creating destinations, which would turn the server into a relay.

## Options considered

1. **A second env-var key, limited to `GET`**: small and closed by default, but all or nothing for reads.
2. **Keys with scopes in the database**: flexible, but needs storage, management routes and rotation
   for a single operator.
3. **A separate public read API**: can hide fields, but duplicates every read route.

For deciding what counts as a read: the HTTP method, or a marker on each route. With a marker, a new
route is safe only if someone remembers it.

## Decision

- Optional `READONLY_API_KEY`, at least 32 characters and different from `ADMIN_API_KEY`.
- It may send `GET` under `/api/v1`. Anything else is `403`, checked on the parent router.
- **A `GET` never writes.** The whole rule depends on it.
- `GET /metrics` stays admin-only.
- `403`, not `401`: the key is valid, and clients end the session on `401`.
- `GET /api/v1/access` tells a client which kind of key it holds.

## Consequences

- ➕ Writes are closed by default, for future routes too. No database change.
- ➖ **Everything the admin API returns is exposed**: event bodies, headers, source IPs and destination
  URLs. Enable it only where that data is public. Secrets and tokens are not, because no response
  contains them.
- ➖ Reads are not rate limited yet: do not publish the key before they are.
- Revisit if readers need to be limited to some projects or fields: that calls for scoped keys.
