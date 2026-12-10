# ADR-0010: HMAC signature verification at ingest

- **Status:** accepted
- **Date:** 2026-12-08
- **Related change:** `openspec/changes/archive/2026-12-08-verify-signatures`

## Context

The token in the ingest URL was the only protection: anyone who learned the URL could post events that
were stored and forwarded as if the provider had sent them. An endpoint needs a way to require proof
that the sender knows a shared secret and that the body was not changed.

## Options considered

1. **One generic scheme** (HMAC-SHA256 of the raw body) — small, covers many senders; no timestamp.
2. **Provider-specific schemes** (Stripe, Slack, Svix…) — better protection per provider, much more
   code and a registry we do not need yet.

Where to check, once the body has been read:

1. **Inside the storing transaction**, under the endpoint row's share lock — a settings change
   applies as soon as its request returns; a rejection costs one extra `SELECT`.
2. **Before it**, with the secret read during the token lookup — cheaper, but a slow upload can be
   stored under a secret that has since been replaced or just added.

## Decision

- Generic `hmac-sha256`: `hex(HMAC_SHA256(secret, raw_body))` in a per-endpoint header (default
  `X-Signature`), optional `sha256=` prefix, any hex case, key = the secret's UTF-8 bytes. Compared
  in constant time, as bytes. A repeated header is rejected.
- Order of checks: token (`404`), then size (`413`), then signature (`401`). A stranger never learns
  that a disabled or revoked token had a secret, and an oversized body is never hashed.
- One `401` for every failure, without `WWW-Authenticate`: no registered scheme describes this.
- Verify inside the storing transaction (option 1). It is CPU work only, so no transaction waits on
  anyone.
- Secrets are encrypted, not hashed (ADR-0005): computing an HMAC needs the secret itself.
- A secret change takes effect at once, with no overlap window.
- A secret that cannot be decrypted fails closed: `500`, nothing stored.
- Rejected requests are not stored, only logged with a reason code. Events have no "verified" flag.

## Consequences

- ➕ An endpoint with a secret stores only authentic bodies; endpoints without one are unchanged.
- ➕ The stored signature is truncated, so a stored event is not a ready-made valid request.
- ➖ A captured signed request can be sent again: there is no timestamp. Revisit with
  `support-provider-signatures`.
- ➖ Rotation can answer `401` to requests signed with the old secret; senders have to retry.
- ➖ The API cannot say whether an event stored before the secret was set was verified, and
  rejections are visible only in logs.
