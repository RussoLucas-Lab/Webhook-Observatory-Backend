## 1. Kick-off

- [x] 1.1 Confirm the Open Questions in `design.md` with the developer (auth header shape, unresolvable hosts, key required at startup, timeout/attempts defaults, production guard, revoked-endpoint routes); update specs/design if any answer differs from the recommendation
- [x] 1.2 Mark `add-destinations` as 🟨 (in progress) in `docs/roadmap.md`
- [x] 1.3 `uv add cryptography`, commit the updated `uv.lock`, rebuild the image (`docker compose up -d --build`) — added and rebuilt

## 2. Configuration

- [x] 2.1 Add `secrets_encryption_key: SecretStr` (required, validator builds `Fernet(key)`; error never echoes the value) to `Settings` in `app/config.py`
- [x] 2.2 Add `allow_private_destinations: bool = False` with a model validator refusing `true` when `app_env == "production"`, and `allowed_destination_ports` (`NoDecode`, comma split, each 1–65535, default `80,443,8080,8443`)
- [x] 2.3 Put a valid, clearly fake Fernet key in `.env.example` (comment "local only"); set a test key in `tests/conftest.py` and `.github/workflows/ci.yml`; remove `DEFAULT_DELIVERY_TIMEOUT_MS` / `DEFAULT_MAX_ATTEMPTS` from `.env.example` and `docs/dev-environment.md` (if Open Question 4 = A)
- [x] 2.4 Unit tests in `tests/unit/test_config.py`: updated "Defaults applied" and "Admin API key of minimum length", missing/invalid encryption key (error names it, value not in message), private destinations refused in production / allowed locally, custom and invalid ports, settings repr hides the encryption key, `.env.example` still loads

## 3. Secret encryption helpers

- [x] 3.1 Create `app/crypto.py` with `encrypt_secret(str) -> bytes` and `decrypt_secret(bytes) -> str` using the configured Fernet key (design D6)
- [x] 3.2 Unit tests `tests/unit/test_crypto.py`: round-trip, same plaintext encrypts to different tokens, ciphertext does not contain the plaintext, decrypting with another key raises `InvalidToken`

## 4. URL safety module

- [x] 4.1 Create `app/url_safety.py`: `UrlRejected` (reason code), `check_url_syntax` (scheme, host, userinfo, fragment, whitespace/control chars, length ≤ 2048, effective port in allowed set), `is_public_ip` (IPv4-mapped unwrap + `is_global`) — design D1/D2
- [x] 4.2 Add `resolve_host` (`loop.getaddrinfo`, 3 s `asyncio.timeout`, `gaierror`/timeout/empty → `host_not_resolvable`) and `validate_destination_url` (syntax always; resolution + every-IP-public unless `allow_private`) — design D4
- [x] 4.3 Unit tests `tests/unit/test_url_safety.py`: every rejected scheme/userinfo/fragment/missing-host/whitespace/long URL; allowed and disallowed ports; `is_public_ip` for loopback, RFC 1918, CGNAT, `169.254.169.254`, `0.0.0.0`, `::1`, `fd00::1`, `::ffff:127.0.0.1`, a public v4 and v6; resolver faked for: private name, mixed public+private, unresolvable, timeout, public; `allow_private=True` skips only resolution; error messages never contain resolved IPs; IP literals `2130706433` and `0x7f.0.0.1` rejected via the real resolver

## 5. Models and migration

- [x] 5.1 Create `app/destinations/__init__.py` and `app/destinations/models.py`: `DestinationStatus` (`StrEnum`), `Destination` (columns, FK, three CHECK constraints, listing index) and `EndpointDestination` (composite PK, two indexes) as in design D8; import in `migrations/env.py`
- [x] 5.2 Generate migration `0005` (`alembic revision --autogenerate -m "create destinations"`), set revision `0005` / `down_revision = "0004"`, review by hand: enum type, CHECKs, indexes with `DESC`, downgrade drops both tables then `destination_status`
- [x] 5.3 Apply with `alembic upgrade head`, then verify `downgrade -1` / `upgrade head` round-trip

## 6. Schemas

- [x] 6.1 Create `app/destinations/schemas.py`: `AuthHeaderIn` (`name` token-alphabet regex, ≤ 100, reserved-name check case-insensitive; `value: SecretStr` 1–4096, no control chars; `extra="forbid"`)
- [x] 6.2 `DestinationCreate` (name, url ≤ 2048, `timeout_ms` 1000–30000 = 10000, `max_attempts` 1–10 = 5, `auth_header: AuthHeaderIn | None = None`, `extra="forbid"`) and `DestinationUpdate` (all optional, not-null validators except `auth_header`, `status: Literal["active","disabled"]`, `extra="forbid"`)
- [x] 6.3 `DestinationRead` (`auth_header_name`, `has_auth_header` computed from the encrypted column; never a value field)

## 7. Destination service and router

- [x] 7.1 Create `app/destinations/service.py`: `create` (validate URL before any query, encrypt, project check, insert), `get`, `list_page` (scoped by project, keyset)
- [x] 7.2 Add `update`: validate `url` (if present) before `SELECT … FOR UPDATE`; apply only changed fields; `auth_header` object → new ciphertext + bump; `null` → clear both columns, bump only if one was set; `updated_at` only on real change (design D9)
- [x] 7.3 Map `UrlRejected` to a `422` problem+json with `errors[].loc = ["body", "url"]` and a generic `msg` (no URL, no IPs), reusing the existing validation-error shape
- [x] 7.4 Create `app/destinations/router.py` with `POST`/`GET /projects/{project_id}/destinations` and `GET`/`PATCH /destinations/{destination_id}`; include in `api_router` (`app/api.py`); the "every admin route is protected" test covers them

## 8. Routes (links) service and router

- [x] 8.1 Add `link` (endpoint `FOR SHARE`, destination lookup, 404 → 409 revoked → 422 cross-project, `INSERT … ON CONFLICT DO NOTHING`) and `unlink` (same checks, `DELETE`, idempotent) to the service
- [x] 8.2 Add `list_linked` (404 unknown endpoint, join links → destinations, keyset on link `created_at` + `destination_id`)
- [x] 8.3 Add `PUT`/`DELETE /endpoints/{endpoint_id}/destinations/{destination_id}` (`204`, empty body) and `GET /endpoints/{endpoint_id}/destinations` to the router

## 9. Integration tests — destinations (`tests/integration/test_destinations.py`)

- [x] 9.1 Fixture that monkeypatches `url_safety.resolve_host` with a fake DNS table; fixture to toggle `ALLOW_PRIVATE_DESTINATIONS` / ports via settings override
- [x] 9.2 Representation and create: response shape, defaults, all options, unknown project `404` (nothing stored), malformed project id `422`, invalid names, out-of-range and boundary numbers, `status`/`id` in body `422`
- [x] 9.3 SSRF: schemes, user info, fragment/missing host/whitespace/too long, ports rejected and accepted, non-public IP literals, alternative notations, private name (IP not in body), mixed resolution, unresolvable, public accepted, dev flag allows private hosts but keeps rules 1–4
- [x] 9.4 Auth header secrecy: value never in create/get/list/patch bodies; DB column has no plaintext and decrypts to the value; two equal values encrypt differently; value not in `DEBUG` logs on create and update; invalid auth headers `422` at `auth_header`, value not echoed, nothing stored
- [x] 9.5 Get and list: existing, disabled readable, unknown `404`, malformed `422`; newest first scoped to project, disabled listed, empty project, walking pages 2/2/1, `limit=201` → `422`, unknown project `404`
- [x] 9.6 Patch: URL + timeout change bumps `updated_at`; unsafe URL `422` with nothing changed (also `name`); disable → re-enable; replace auth header (decrypts to new value); remove auth header; rename keeps auth header; `{}`/same values/`auth_header: null` when absent are no-ops; invalid values `422` unchanged; unknown `404`; malformed `422`
- [x] 9.7 Auth: unauthenticated create stores nothing (and resolver not called); unauthenticated PATCH leaves `active`

## 10. Integration tests — routes (`tests/integration/test_destination_routes.py`)

- [x] 10.1 Link: `204` empty body + listed; idempotent (listed once); concurrent links of the same pair (`asyncio.gather`) → both `204`, one row; cross-project `422`; unknown endpoint/destination `404`; malformed ids `422` at the right `loc`; revoked endpoint `409`; disabled endpoint and destination linkable
- [x] 10.2 Unlink: `204` and no longer listed, destination unchanged; idempotent when not linked; events of the endpoint unchanged; unknown `404`; revoked endpoint `409` and route kept
- [x] 10.3 List linked: most recent link first and only linked ones; auth value not in body; no links → empty page; walking pages 2/2/1; revoked endpoint still listable; unknown endpoint `404`
- [x] 10.4 Auth: unauthenticated link creates nothing; unauthenticated unlink keeps the route

## 11. Docs and quality gates

- [x] 11.1 Update `docs/api.md` (destinations and routes): representation, `auth_header` object and `null`, ranges/defaults, `422` URL rules, link/unlink `204` idempotency, `409` revoked, `422` cross-project, list order
- [x] 11.2 Update `docs/security.md` (module path `app/url_safety.py`, unresolvable host → rejected, resolver timeout, production guard for `ALLOW_PRIVATE_DESTINATIONS`, reserved auth header names) and `docs/architecture.md` code layout (`url_safety.py` and `crypto.py` at `app/` level)
- [x] 11.3 Update `docs/data-model.md` (`destinations` CHECK constraints and listing index; `endpoint_destinations` indexes) and `docs/dev-environment.md` (`SECRETS_ENCRYPTION_KEY` required, how to generate it)
- [x] 11.4 Run `ruff check . --fix` and `ruff format .`; both clean
- [x] 11.5 Run full `pytest` against the test database; all green
- [x] 11.6 Check `/docs` manually: destination and route operations show their models; no response model exposes an auth header value — checked on `/openapi.json`, which `/docs` renders
- [x] 11.7 Demo check with Compose: create a destination `http://httpbin:8080/status/200` (dev flag on), link it to an endpoint, list it; confirm `http://169.254.169.254/` is rejected — rejection checked with the dev flag off (with it on, the IP rule is skipped by design)
- [x] 11.8 Mark the change ✅ in `docs/roadmap.md` when archiving
