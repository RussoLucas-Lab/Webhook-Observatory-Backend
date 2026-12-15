## 0. Preconditions

- [x] 0.1 `limit-request-body` and `add-read-only-access` are archived; Lucas has answered "Decisions for Lucas"

## 1. Settings

- [x] 1.1 `demo_mode`, `client_ip_header` and `port` in `app/config.py` with validators; `.env.example`
- [x] 1.2 Unit tests: defaults, `DEMO_MODE` without `READONLY_API_KEY`, invalid header name, invalid port

## 2. Seed (verifiable alone: run it and open the dashboard)

- [x] 2.1 Demo ids and scenario definitions in `app/demo/`; seed of the resources (D2)
- [x] 2.2 Seven days of deterministic history, including the replayed event
- [x] 2.3 Tests: a second run changes nothing; a gap is filled; `PUBLIC_BASE_URL` changes the URLs; window limited by `RETENTION_DAYS`; refuses to run with the mode off; the worker claims no seeded delivery; no token in output or logs

## 3. Receivers and scenarios (verifiable alone: fire one and watch it)

- [x] 3.1 `POST /demo/receivers/{scenario}` (D7) and its tests
- [x] 3.2 `POST /demo/webhooks` (D3): schemas, templates, use of `store_event`
- [x] 3.3 Tests: each scenario end to end with the worker; extra members → `422`; visitor headers, address and user agent are not stored; `503` without seed
- [x] 3.4 Include the router only in demo mode; test that with the mode off the routes answer `404` and the OpenAPI document does not change

## 4. Limits

- [x] 4.1 `app/client_ip.py` (D6) with unit tests: no header configured, valid, repeated, garbage, IPv6 `/64`
- [x] 4.2 Per-client middleware `app/demo/limits.py` (D5), with the clock injected so tests do not sleep
- [x] 4.3 Hourly cap (D4); check the plan with `EXPLAIN`
- [x] 4.4 Tests: limit reached and window reset; two addresses do not affect each other; exempt paths; bounded memory; cap reached by several addresses; `429` problem+json with `Retry-After`, readable from an allowed origin
- [x] 4.5 Declare `429` in OpenAPI in demo mode, with a walker test

## 5. Launcher

- [x] 5.1 `app/demo/__main__.py` (D8)
- [x] 5.2 Tests: either child exiting stops the other with a non-zero status; `SIGTERM` stops both with status 0; a failed migration starts nothing
- [x] 5.3 Build the `runtime` image and run the local check of the design; note the memory in the PR

## 6. Docs and quality

- [x] 6.1 `docs/deployment.md`: services, environment variables, database URL format, same region, key generation, no payment method on the free accounts
- [x] 6.2 In the same document, the checklist to run before sharing the link: 30 MB body without a key; every write with the read-only key; 11 demo webhooks in a minute; a forged `CF-Connecting-IP` and `X-Forwarded-For`; `/metrics` with the read-only key; a request from a foreign origin
- [x] 6.3 ADR-0016 "Demo mode" and index row; `docs/security.md`, `docs/roadmap.md`, `README.md`
- [x] 6.4 Full `pytest`, `ruff check . --fix`, `ruff format .`
- [x] 6.5 `openspec validate add-demo-mode --strict` passes; show Lucas the diff summary before archiving
