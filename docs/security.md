# Security and privacy

The service accepts arbitrary data from the internet and makes HTTP requests to user-configured
URLs. Both directions need care.

## API authentication

- Single operator, single secret: `ADMIN_API_KEY` env var (≥ 32 random chars). See ADR-0003.
- Header `Authorization: Bearer <key>`, compared with `hmac.compare_digest`.
- Applied as a router-level dependency on `/api/v1`, so a new route can't forget it.
- Rotation = change the env var and restart.

### Read-only key (optional)

`READONLY_API_KEY` (≥ 32 chars, different from the admin key) can `GET` under `/api/v1` and nothing
else; `/metrics` stays admin-only. Off by default. See ADR-0015.

> **Enable it only on an instance whose data is public.** It reads everything the admin API returns:
> event bodies, headers and source IPs, and destination URLs. It does not see ingest tokens,
> signature secrets, destination auth values or API keys, because no response contains them.

- Writes are closed by default: the rule is "not `GET` → `403`", so a `GET` must never write.
- It is handled like any credential (never logged or returned), even if the operator publishes it.
- Requests are rate limited only in [demo mode](#public-demo-mode): do not publish the key without it.

## Public demo mode

`DEMO_MODE=true` (off by default, requires `READONLY_API_KEY`). See ADR-0016 and
[deployment.md](deployment.md).

- Visitors send a scenario name and nothing else (`extra="forbid"`). The body, headers and query of
  the event are written by the server, and `source_ip` is `NULL`.
- The demo endpoints' ingest tokens are generated, hashed and discarded.
- `/demo/webhooks` and `/demo/receivers/*` need no credential. Receivers read no body and use no
  database.
- Limits per client address and minute: 10 demo webhooks, 240 other requests; `/health`, receivers
  and CORS preflights are exempt. At most 10,000 addresses are tracked, IPv6 grouped by `/64`.
  Plus 60 demo webhooks per hour from everybody together.
- The client address is the TCP peer, or the header named by `CLIENT_IP_HEADER` when it is present
  exactly once and holds an address. Name only a header that the proxy in front overwrites. The
  address is a counter key: never stored or logged by the application. (Uvicorn's access log shows
  the TCP peer, as always.)

## Ingest tokens

- Generated with `secrets.token_urlsafe(32)` (~256 bits). Not sequential, not derived from ids.
- Stored as `sha256(token).hexdigest()` plus an 8-char `token_prefix` for display.
  A fast hash is fine here because the token has high entropy (unlike passwords, it can't be brute-forced
  from a dictionary), and it allows a direct indexed lookup.
- Returned once in the create response (`token`, `ingest_url`); never again.
- Unknown, disabled and revoked tokens get an identical `404` (same body, no timing-dependent branches
  beyond the hash lookup).

## HMAC signature verification (optional per endpoint)

See ADR-0010.

- Scheme `hmac-sha256`: `hex(HMAC_SHA256(secret, raw_body))`, read from `signature_header`
  (default `X-Signature`, matched without regard to case). The key is the secret's UTF-8 bytes. A
  `sha256=` prefix is accepted and stripped; hex digits may be upper or lower case.
- Computed over the **raw body bytes** before any parsing. URL, query and headers are not signed.
- Compared with `hmac.compare_digest` on bytes (constant time, and no error on non-ASCII input).
- Missing, repeated, malformed or wrong → one identical `401` without `WWW-Authenticate`, no event
  stored. The log has the endpoint id and a reason code.
- Order: token (`404`), size (`413`), signature (`401`). Only the holder of a valid, active token can
  learn that an endpoint wants a signature.
- Verified inside the transaction that stores the event, under the endpoint row lock: once a
  `PATCH` has returned, its settings apply, also to requests still being received.
- Rotation replaces the secret at once; there is no window where both work.
- A secret that cannot be decrypted fails closed: `500`, nothing stored. Re-enter it with `PATCH`.
- The secret must be readable to verify, so it's stored **encrypted** (Fernet), not hashed.
- Known gap: no replay protection. A captured, signed request can be sent again. Timestamp tolerance
  windows and provider-specific schemes (Stripe, GitHub…) are possible future changes.

## Event id (deduplication)

- The provider's event id is untrusted sender text. It is stored and returned by the admin API, but
  never logged.
- `event_id_header` cannot be a name whose value is redacted, nor the `signature_header`: either would
  copy a hidden value in clear into `external_event_id`.
- Duplicates are reported only to requests that passed the token, size and signature checks, so a
  stranger cannot probe which ids are known. The `200` carries only the stored event's id and time.

## Stored secrets

- HMAC secrets and destination auth header values are encrypted with Fernet using
  `SECRETS_ENCRYPTION_KEY` (generate with `Fernet.generate_key()`). See ADR-0005.
- Secrets are write-only in the API: responses expose `has_signature_secret` / `has_auth_header`.
- `SECRETS_ENCRYPTION_KEY` is required and validated at startup (`app/crypto.py` does the work).
- An auth header cannot override the headers the system sets (`Host`, `Content-Length`,
  `Content-Type`, `Transfer-Encoding`, `Connection`, `User-Agent`, `Idempotency-Key`,
  `X-Webhook-Observatory-*`), and its value cannot contain control characters (header injection).
- Losing the key makes stored secrets unreadable → re-enter them. Key rotation is out of scope for V1.

## Inbound payload handling

- Every other request body (the admin API) is limited to `MAX_REQUEST_BODY_BYTES` (default `65536`),
  with or without a valid key: FastAPI reads and parses a body *before* it checks the key. A larger
  one is `413`, from `Content-Length` before reading, or by counting bytes as they arrive. The limit
  is a middleware (`app/body_limit.py`), so new routes are covered by default. A very large value
  brings the memory exhaustion back.
- The key is still checked after the body is read, so a keyless request with malformed JSON gets
  `422`, not `401` (possible future change `authenticate-before-body`).
- Ingest size limit `MAX_INGEST_BODY_BYTES` (default `1048576`; per-endpoint is a possible future change).
  Reject early on `Content-Length`, and also count bytes while streaming the body (the header can lie).
- Never assume JSON. Store raw bytes.
- Header and query filtering — **denylist + redaction**, so the operator still sees that a header existed:
  - always redacted: `authorization`, `proxy-authorization`, `cookie`, `set-cookie`, `x-api-key`;
  - redacted if the name contains `token`, `secret`, `password`, `passwd`, `api-key`, `apikey`, `session`;
  - names are compared lower-cased with `_` read as `-` (`access_token`, `API_KEY`);
  - on an endpoint with a secret, its `signature_header` is stored truncated (first 8 chars + `…`),
    unless the rules above already redact it;
  - value replaced by `"[REDACTED]"`.
- Hop-by-hop headers (`connection`, `transfer-encoding`, …) are dropped.
- A NUL in a query name or value is stored as U+FFFD (`jsonb` rejects it).
- No DB transaction is open while the body is read, so slow senders cannot exhaust the pool.
- The raw body download is attacker-controlled content: `nosniff`, `Content-Disposition: attachment`
  and `Content-Security-Policy: sandbox`.
- `source_ip` is the TCP peer (`NULL` for demo webhooks). Uvicorn runs with `--no-proxy-headers`, so `X-Forwarded-For` is not
  trusted.

## Outbound requests: SSRF prevention

A destination URL is user input that makes our server send requests. Without checks, it could reach
`localhost`, the Docker network, or a cloud metadata service. See ADR-0006.

Validation (`app/url_safety.py`, shared by the API and the worker), run **on create/update and again
before every attempt**:

1. Scheme must be `http` or `https`.
2. No userinfo (`user:pass@host`), no fragment, host required; no whitespace or control characters,
   at most 2048 characters.
3. Port must be 80, 443 or in `ALLOWED_DESTINATION_PORTS` (default `80,443,8080,8443`).
4. Resolve the host (`getaddrinfo`, 3 s timeout); **every** resolved IP must be public. An address
   is accepted only if it `is_global` and is neither `is_multicast` nor `is_reserved`: this rejects
   loopback, private, carrier-grade NAT, link-local (incl. `169.254.169.254`), multicast, reserved and
   unspecified. `is_global` alone is true for multicast and the NAT64 prefix. IPv4-mapped IPv6 is
   unwrapped first. A host that does not resolve, or times out, is rejected (fail closed). At send time no request
   is made, and the attempt is retried later (`dns_error`), checked again from scratch.
5. Bare IP literals, in any notation the resolver accepts, are checked the same way.

Resolution happens before any database query, so a slow name server never holds a transaction or a
row lock. Error messages and logs carry a reason code, never the URL or the resolved addresses.

Request behavior:

- `follow_redirects=False` (a `3xx` is a permanent failure).
- Timeout per destination (1–30 s); connect timeout ≤ 5 s.
- Response body read up to 2 KB for `response_excerpt`, then the stream is closed.
- No proxy env vars inherited (`trust_env=False`).

Known gap (documented, acceptable for V1): DNS rebinding between our check and HTTPX's own resolution.
Mitigations for later: pin the connection to the validated IP with a custom transport, and network-level
egress rules in any real deployment.

Local development: `ALLOW_PRIVATE_DESTINATIONS=true` (only in `.env` for local) skips step 4 so the
`httpbin` container can be used as a destination. It defaults to `false`, and the process refuses to
start with `true` when `APP_ENV=production`.

## Logging

Never log: tokens, admin key, secrets, signature values, auth headers, full bodies.
Log ids (`event_id`, `delivery_id`, `endpoint_id`) and normalized error codes instead.

Logs are JSON lines (ADR-0012, fields in [observability.md](observability.md#fields)):

- Only a fixed set of member names is written, so a careless `extra={"body": …}` or
  `extra={"headers": …}` writes nothing. The set checks names, not values: never put a value that
  came from a request, a response or a secret into one of them.
- JSON escaping keeps every record on one line, so no value can forge a second one.
- A client's `X-Request-ID` is echoed and logged, so it is reused only when it is a single value of
  1–64 `[A-Za-z0-9._-]`; anything else is replaced and not logged. It is a correlation label: never
  use it for authorisation, and never put a secret in it, since a well-formed value is written as is.
- Exception text: an unhandled API error logs the stack trace (SQL parameters are hidden by
  `hide_parameters=True`, and the route template is logged, not the path). The worker's send path
  and the health check log the class name only: HTTPX and driver messages hold URLs, hosts, users.
- `httpx` and `httpcore` are capped at `WARNING` in both processes: below that they log URLs.
- Metrics are not logs: see [Metrics](#metrics).

The ingest token is in the URL path, so:

- problem+json `instance` is `/ingest/[REDACTED]`, also for `//ingest/…`;
- a trailing slash is `404`, not a redirect that would repeat the token in `Location`;
- a filter on `uvicorn.access` rewrites ingest paths and drops their query string;
- Uvicorn runs with `--ws none`: it logs WebSocket upgrade paths outside the access log.

The provider's event id is also in a URL: `GET /api/v1/events?external_event_id=…`. A second filter
on `uvicorn.access` shows its value as `[REDACTED]` (every occurrence, percent-encoded names
included) and leaves other parameters as sent. A new sensitive query parameter has to be added to
that filter (`app/logging_filters.py`).

A reverse proxy in front of the API would need the same redaction in its own logs.

## Metrics

- `GET /metrics` on the API needs the admin key: the API port is the one exposed to the internet,
  and traffic volume, rejection rate and backlog are not public information. The key is compared in
  constant time and a failure gets the same `401` as the admin API.
- **The label rule:** label names are `result` and `outcome`, and their values come from fixed
  lists in the code. Never an id, token, URL, host, header, query value, provider event id,
  signature, secret or part of a body, in a label or anywhere in the output. A test sends markers
  through every input and scans both bodies.
- The worker's port (`WORKER_METRICS_PORT`) has no authentication: `prometheus-client`'s server
  does not support it, and the output holds only counts with closed labels. It is published by
  Compose on `127.0.0.1` only, and no deployment should expose the worker. `WORKER_METRICS_PORT=0`
  turns it off.
- A database failure while scraping logs the exception's class name only (`error_type`), never a
  host, user or password.

## Data retention

- `RETENTION_DAYS=7` (`0` disables). The worker deletes events older than that, with their
  deliveries and attempts, skipping events with non-terminal deliveries
  ([reliability.md](reliability.md#retention)).
- A deleted event's provider id is free again: keep `RETENTION_DAYS` longer than the longest
  provider retry window (Stripe retries for up to 3 days).
- Retention records carry counts only, never ids, headers, bodies or URLs.
- Backups are outside retention: whoever keeps them keeps the data.
- Use only fictitious data in demos.

## Checklist for every change

- [ ] New admin routes are under the authenticated router.
- [ ] No secret appears in responses, logs, exceptions or test snapshots.
- [ ] New outbound calls go through `url_safety` and the shared HTTP client settings.
- [ ] Inputs have size/length limits.
