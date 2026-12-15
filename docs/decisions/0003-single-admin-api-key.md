# ADR-0003: Single admin API key, no workspaces

- **Status:** accepted
- **Date:** 2026-12-03
- **Complemented by:** [ADR-0015](0015-read-only-api-key.md) (optional read-only key)

## Context

The original proposal had workspaces with isolation between tenants. This is a personal lab with one
operator; multi-tenancy would add a `workspace_id` to every query and a user/credential model without
teaching much about the core problem (reliable webhook delivery).

## Decision

- One secret, `ADMIN_API_KEY`, sent as `Authorization: Bearer <key>` on `/api/v1/**`.
- Projects are top-level resources. No users, no workspaces.
- Ingest tokens are a separate credential type and never grant admin access.

## Consequences

- ➕ Minimal auth code; focus stays on ingestion and delivery.
- ➖ No per-user audit, no tenant isolation. Not suitable for multiple users as-is.
- If needed later: add `workspaces` + per-workspace API keys and scope every query by workspace
  (and add IDOR tests). The project table is the natural place to attach `workspace_id`.
