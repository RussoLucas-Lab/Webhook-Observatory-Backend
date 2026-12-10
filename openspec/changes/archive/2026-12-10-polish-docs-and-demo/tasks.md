## 1. Kick-off

- [x] 1.1 Mark `polish-docs-and-demo` as 🟨 (in progress) in `docs/roadmap.md`
- [x] 1.2 Check that Bruno (desktop app) is installed and still uses the `.bru` file format by default. If it now defaults to the YAML collection format, stop and confirm with the developer before continuing (design D3 risk)

## 2. Collection coverage and credential tests (write first, they fail)

- [x] 2.1 Create `tests/unit/test_request_collection.py` (unit, no DB, no network) with a small helper that reads `bruno/**/*.bru` (excluding `collection.bru`, `folder.bru`, `environments/`) and returns `(file, method, url)`. It raises when a request file has no recognizable method block, and it fails when `bruno/` does not exist (design D3, D5)
- [x] 2.2 Test for "Every operation has a request" / "An operation without a request" / "A request for a route that does not exist": build `(METHOD, shape)` sets from `create_app().openapi()["paths"]` and from the collection, assert both differences are empty, and make the failure message list missing operations and unknown requests with their file paths
- [x] 2.3 Unit tests for the helper on in-memory or `tmp_path` fixtures: a missing operation is reported, an extra request is reported, `{{var}}` and `{param}` segments match, the query string and `{{baseUrl}}` are ignored, and an unparsable file raises
- [x] 2.4 Credential rules (design D4) as a function over the parsed files plus tests on `tmp_path` fixtures for each scenario of "The request collection contains no credentials": literal bearer token or `Authorization` header fails, literal ingest token fails, `adminApiKey`/`ingestToken` in a plain `vars {}` block fails, and the variable-only form passes. Each failure test asserts that the literal value does **not** appear in the assertion message
- [x] 2.5 `compose.yaml`: add `./bruno:/app/bruno:ro` to the `api` service volumes (design D5)

## 3. Bruno collection

- [x] 3.1 Create `bruno/bruno.json`, `bruno/collection.bru` (collection-level `auth:bearer` with `{{adminApiKey}}`) and `bruno/environments/local.bru` (`baseUrl`, `httpbinUrl`, `vars:secret [ adminApiKey, ingestToken ]`)
- [x] 3.2 Feature folders `health/`, `metrics/`, `projects/`, `endpoints/`, `destinations/`, `events/`, `deliveries/`, `ingest/`: one request per OpenAPI operation, using `auth: inherit` (or `auth: none` for health and ingest), with example bodies that use only fictitious data
- [x] 3.3 `demo/` folder: requests `01`–`12` covering the eight steps of `docs/product.md#demo-scenario`, with post-response scripts that set `projectId`, `endpointId`, `ingestToken`, `destinationId`, `eventId` and `deliveryId`. Add a short `docs` block on the "watch the delivery" step (re-send until `dead_letter`, about 90 s with `.env.example`, needs `ALLOW_PRIVATE_DESTINATIONS=true`)
- [x] 3.4 Run `docker compose up -d` (picks up the new mount), then `docker compose run --rm api pytest tests/test_request_collection.py`. All tests in group 2 pass
- [x] 3.5 Manual check by the developer: open the collection in Bruno, set the secret `adminApiKey`, run the `demo/` folder end to end against the local stack, and confirm `git status` shows no change to `environments/local.bru` after entering the secret

## 4. ADR and docs review

- [x] 4.1 Review ADR-0001 to ADR-0014 with the checklist in design D8 (matches code, no stale future tense, links resolve, consequences complete). Fix facts in place, and list any decision that no longer holds for the developer instead of rewriting it
- [x] 4.2 Create `docs/decisions/README.md`: a table with number, title (link) and a one-line summary per ADR, and a note on how to add one (copy `0000-template.md`)
- [x] 4.3 Review `docs/*.md` for stale or future-tense statements about implemented features. At minimum, fix the "Simplifications" table in `docs/README.md` (`/metrics` exists, and say what the OpenTelemetry status is), and add `decisions/README.md` to the index
- [x] 4.4 `docs/dev-environment.md`: add a "Bruno" section (install, open `bruno/`, select the `local` environment, set the `adminApiKey` secret, keep the `.bru` format). `docs/product.md`: link the demo scenario to `bruno/demo/`

## 5. README

- [x] 5.1 Rewrite `README.md` with the structure in design D6: pitch, what it demonstrates, Mermaid architecture diagram, quickstart, demo (GIF placeholder + script + Bruno), API at a glance, design highlights linking ADRs, logs/metrics/troubleshooting (shortened), docs map and non-goals. Keep every command that exists today, and keep them PowerShell-friendly
- [x] 5.2 Check that the Mermaid diagram renders: preview it on GitHub after the push, or in the VS Code Markdown preview with Mermaid support. Check that every relative link in `README.md` resolves to an existing file or heading

## 6. Visual assets (developer, manual)

- [x] 6.1 Developer records `docs/assets/demo-run.gif` of `scripts/v1_demo.py` (cropped terminal, sped-up waits, ≤ 5 MB, no key or token visible)
- [x] 6.2 Developer captures `docs/assets/swagger-ui.png`, `docs/assets/delivery-attempts.png` and `docs/assets/bruno-demo.png` (each ≤ 500 KB, fictitious data, no Authorize dialog, no secret visible)
- [x] 6.3 Embed the images in `README.md` with alt text, plus a line saying which version they were captured on. Check the file sizes with `Get-ChildItem docs/assets`

## 7. Verification and close

- [x] 7.1 `docker compose run --rm api ruff check .` and `docker compose run --rm api ruff format --check .` are clean
- [x] 7.2 `docker compose run --rm api pytest` passes in full (the new tests included). `git grep` for the local admin key value in `bruno/` and `docs/` finds nothing (ingest tokens have no fixed prefix, so they are covered by the credential test instead)
- [x] 7.3 Confirm that no file under `app/` or `migrations/` changed (`git diff --stat main -- app migrations` is empty apart from what the base branch brings)
- [x] 7.4 Mark `polish-docs-and-demo` as ✅ in `docs/roadmap.md` and archive the change with `/opsx:archive`
