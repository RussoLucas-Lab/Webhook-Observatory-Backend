# ADR-0007: Keyset cursor pagination for list endpoints

- **Status:** accepted
- **Date:** 2026-12-04
- **Related change:** `openspec/changes/archive/2026-12-04-add-admin-auth-and-projects`

## Context

Every admin list endpoint returns `{ "items": [...], "next_cursor": ... }`, newest first. Rows keep
arriving while a client pages (events especially), and several rows can share a timestamp because
`now()` is the transaction start time.

## Options considered

1. **`OFFSET` / `LIMIT`** — trivial, but new rows shift later pages (duplicates, gaps) and the cost
   grows with the offset.
2. **Keyset on `created_at` only** — stable under inserts, but skips or repeats rows when equal
   timestamps straddle a page boundary.
3. **Keyset on `(created_at, id)`** — stable and total; slightly more code.

## Decision

Option 3, implemented once in `app/pagination.py`:

- Order by `(created_at DESC, id DESC)`; the next page is `(created_at, id) < (cursor)`. The `id`
  tie-breaker makes the order total.
- Fetch `limit + 1` rows to know whether another page exists, without a `COUNT`.
- The cursor is base64url (no padding) of `{"t": "<ISO 8601, microseconds>", "i": "<uuid>"}`.
  Clients treat it as opaque.
- The cursor is **not signed**: using it requires the admin key, and tampering only changes which
  slice of already-visible data is returned. Malformed values are `422` and are not echoed.

## Consequences

- No jumping to page N and no total count.
- Later list endpoints reuse the helper with their own sort column, and large tables need an index
  matching `(sort_column DESC, id DESC)`. `projects` has none: it stays tiny.
- Signing the cursor would be needed if lists ever became scoped per user.
