## Why

There is one credential and it can do everything. To let portfolio visitors look around a public
instance, the key has to be public too, and with `ADMIN_API_KEY` that means anyone can create
destinations (turning the server into a relay), disable endpoints, replay events or cancel deliveries.

This change adds a second, optional key that can only read. It is not in `docs/roadmap.md`: it comes
from the review before the portfolio deployment. It goes after `limit-request-body` and before
`add-demo-mode`.

## What Changes

- New optional setting `READONLY_API_KEY`. Without it nothing changes.
- With that key, every `GET` under `/api/v1` works and every other method gets `403` problem+json
  before the handler runs.
- `GET /metrics` stays admin-only: `403` with the read-only key.
- New `GET /api/v1/access` → `{"access": "admin"}` or `{"access": "read_only"}`, so the frontend knows
  which actions to disable without trying them.
- OpenAPI declares `403` where it can happen.
- New ADR-0015, complementing ADR-0003.

### What a read-only key can see

Everything the admin API returns, so **it must only be enabled on an instance whose data is public**:
event bodies, headers and source IPs, and destination URLs. It cannot see ingest tokens, signature
secrets, destination auth values or API keys, because no response contains them.

### Non-goals

- No users, roles, scopes or per-project keys; no keys in the database.
- No hiding of fields from the read-only key.
- No change to ingest, which keeps its own token.

## Capabilities

### New Capabilities
- (none)

### Modified Capabilities
- `admin-auth`: a second credential limited to reads, the `403` it gets elsewhere, and the route that
  tells a client what its key allows.
- `app-configuration`: the new optional setting and its validation.

## Impact

- Code: `app/config.py`, `app/auth.py`, `app/api.py`, `app/metrics/router.py`, `app/openapi.py`, new
  `app/access.py` (one route).
- Database: none.
- API: additive. One new `GET`; `403` is new and only for the new key.
- Bruno: one request for the new route (required by the collection coverage test).
- Frontend (separate repo, later): regenerate types, read `/access`, disable write actions.
- Docs: `docs/api.md`, `docs/security.md`, `docs/dev-environment.md`, `docs/roadmap.md`,
  `.env.example`, ADR-0015 and the ADR index.

## Decisions for Lucas

1. **How does the frontend learn that it is read-only?**
   - A. `GET /api/v1/access`.
   - B. The frontend compares the key with the demo key it was built with.
   - C. It finds out from the first `403`.
   - **Recommendation: A.** The server is the one that knows. B breaks if someone types the key by
     hand, and C shows buttons that do not work.

2. **`403` or `401` for a write with the read-only key?**
   - A. `403`: the key is valid, the action is not allowed.
   - B. `401`, like any other rejection.
   - **Recommendation: A.** The frontend ends the session on `401`, so with B a visitor who clicks
     "Replay" would be logged out.

3. **What decides "read"?**
   - A. The HTTP method: `GET` only.
   - B. A marker on each route.
   - **Recommendation: A.** A new write route is closed by default, with nothing to remember. No `GET`
     in this API writes anything.
