# ADR-0006: Outbound URL safety (SSRF mitigation)

- **Status:** accepted
- **Date:** 2026-12-03

## Context

Destinations and replays make the server send HTTP requests to user-supplied URLs. Without checks the
service becomes a proxy into `localhost`, the Docker network or cloud metadata endpoints.

## Decision

- Validate on create/update **and before every attempt**: http/https only, no userinfo, allowed ports,
  resolve DNS and require every IP to be global (`ipaddress.is_global`), unwrap IPv4-mapped IPv6.
- Never follow redirects; treat `3xx` as a permanent failure.
- `trust_env=False`, bounded timeouts and bounded response reads.
- `ALLOW_PRIVATE_DESTINATIONS` (default `false`) exists only so local demos can target the `httpbin` container.

## Consequences

- ➕ Blocks the common SSRF paths with little code; logic is unit-testable.
- ➖ DNS rebinding between our resolution and the HTTP client's is still possible. Accepted for V1;
  fix later by pinning the connection to the validated IP (`pin-outbound-connections`) and, in any real
  deployment, with network egress rules.
