# ADR-0004: Store the raw request body as bytes

- **Status:** accepted
- **Date:** 2026-12-03

## Context

Webhooks are not always JSON (form-encoded, XML, plain text). Signatures are computed over exact
bytes; re-serializing JSON changes whitespace and key order and breaks verification and faithful replay.

## Decision

- Store `raw_body` as `bytea`, exactly as received, plus `content_type` and `body_size`.
- No parsed JSON column for now. The API returns the body as text if it decodes as UTF-8, otherwise base64,
  and offers `/events/{id}/body` with the original content type.
- Deliveries forward the raw bytes with the original `Content-Type`.

## Consequences

- ➕ Faithful inspection, correct HMAC verification, byte-exact replay.
- ➖ No querying inside JSON payloads (e.g. filter by `type`). Add a `jsonb` column later if needed.
- Body size is bounded by `MAX_INGEST_BODY_BYTES` (default 1 MiB), which keeps rows reasonable.
