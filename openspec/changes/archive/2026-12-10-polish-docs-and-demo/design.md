## Context

All behavior on the roadmap exists and has been archived. What is missing is presentation:

- `README.md` is a run-book. It has no diagram and no overview of what the system shows.
- Manual exploration means Swagger UI (copy ids by hand) or `scripts/v1_demo.py`, which runs the
  scenario non-interactively.
- `docs/` grew one change at a time. Some statements are stale. For example, the "Simplifications"
  table in `docs/README.md` still says `/metrics` comes "later". The ADRs have not been checked
  against the final code, and there is no ADR index.

Constraints: no runtime behavior change, no new project dependency, and everything must work on
Windows/PowerShell with Docker Desktop. Only `app/`, `tests/`, `migrations/` and `alembic.ini` are
mounted into the `api` container. The Dockerfile copies only `app/`, `migrations/` and
`alembic.ini`.

## Goals / Non-Goals

**Goals:**
- Someone opening the GitHub page understands what the system does, how it is built and how to
  run the demo within a couple of minutes.
- A Bruno collection makes every API operation one click away and replays the V1 demo scenario
  step by step.
- CI catches drift between the API and the collection, and catches a committed credential in it.
- The docs and ADRs describe the code as it is.

**Non-Goals:**
- Any change in `app/`, migrations or the OpenAPI contract.
- `bru run` in CI against a live stack (possible future change).
- Generating the collection from OpenAPI.
- Frontend material and hosted demos.

## Decisions

### D1. Collection layout

```
bruno/
  bruno.json                 # collection metadata; "type": "collection"
  collection.bru             # collection-level auth: bearer {{adminApiKey}}
  environments/local.bru     # baseUrl, httpbinUrl; vars:secret [adminApiKey, ingestToken]
  health/  metrics/  projects/  endpoints/  destinations/  events/  deliveries/  ingest/
  demo/01-create-project.bru … demo/08-…   # the product.md scenario, in order (seq)
```

Feature folders mirror the OpenAPI tags, so they double as browsable API reference. The `demo/`
folder follows the eight steps in `docs/product.md#demo-scenario`. A post-response script captures
ids and the token into runtime variables (`bru.setVar("projectId", res.body.id)`,
`bru.setVar("ingestToken", res.body.token)`), so the next step needs no copy-paste. Demo requests
count toward coverage like any other request.

Admin auth is set once in `collection.bru` (`auth:bearer { token: {{adminApiKey}} }`). Requests use
`auth: inherit`, and `GET /health` and `POST /ingest/{token}` use `auth: none`. One place to look
means one place that can leak.

*Alternatives:* a single `requests.http` file (weaker chaining, tied to an editor), or a collection
generated from OpenAPI (no demo flow, and it drifts just the same). You chose Bruno.

### D2. Secrets stay out of git through Bruno secret variables

`environments/local.bru` declares `vars:secret [ adminApiKey, ingestToken ]`. Bruno keeps the
values of secret variables in its own local app storage, not in the `.bru` file, so the committed
environment only says that the variables exist. `ingestToken` is set at runtime by the demo's
"create endpoint" step anyway. `baseUrl` (`http://localhost:8000`) is not a secret and is
committed.

*Why not a gitignored `bruno/.env` with `{{process.env.ADMIN_API_KEY}}`?* It works too, but it adds
a second `.env` file to remember. Secret variables are Bruno's built-in mechanism for this.

### D3. Coverage test: a minimal `.bru` reader, no new dependency

`tests/unit/test_request_collection.py` is a plain unit test (no database, no network):

1. Load the operations from `create_app().openapi()["paths"]`. Each one becomes a `(METHOD,
   shape)` pair, where the shape is the path with every `{param}` segment replaced by `*`.
2. Walk `bruno/**/*.bru`, excluding `bruno.json`, `collection.bru`, `folder.bru` and
   `environments/`. Read the HTTP block (`get {`, `post {`, `patch {` …) and its `url:` line.
   Strip `{{baseUrl}}` and the query string, and replace every `{{var}}` segment with `*`.
3. Assert both set differences are empty. The failure message lists the missing operations, and
   the unknown requests together with their file paths.

The `.bru` grammar we rely on is tiny: a top-level block named after the HTTP method, with a
`url:` key. A regular expression is enough, so a parser library is not worth adding. **A request
file with no recognizable method block fails the test instead of being skipped.** That way a
Bruno format change cannot quietly turn coverage off.

*Alternative:* run Bruno's own parser (`@usebruno/lang`) through Node in CI. It is more exact, but
it pulls a Node toolchain into a Python repository for a single check.

### D4. Credential test rules

These rules run in the same module, over the same files:

- Every `token:` inside an `auth:bearer` block, and every `Authorization:` header value, must be
  exactly `{{adminApiKey}}` (with an optional `Bearer ` prefix for headers).
- In every URL whose path contains `/ingest/`, the next segment must be exactly `{{ingestToken}}`.
- `environments/*.bru`: `adminApiKey` and `ingestToken` must appear in `vars:secret` and must not
  appear as keys in a plain `vars {}` block.
- Failure messages name the file and the rule, and never print the offending value. This is the
  same rule as the logs: a test report is also output that can leak.

### D5. Make `bruno/` visible to pytest in the container

Add `./bruno:/app/bruno:ro` to the `api` service volumes in `compose.yaml`, next to the existing
`./tests` mount. CI runs pytest on the checked-out tree, so it needs no change. Without this mount,
`docker compose run --rm api pytest` would fail the coverage test because the folder is missing.
The test treats a missing `bruno/` directory as a failure, never as a skip.

### D6. README structure (entry point, not a duplicate of docs/)

Sections in order:

1. Pitch (two sentences)
2. What it demonstrates (bullets: Postgres as queue with `SKIP LOCKED`, at-least-once delivery
   with retries and dead letter, replay, HMAC, dedup, SSRF guard, JSON logs, metrics, retention)
3. Architecture: the overview Mermaid flowchart from `docs/architecture.md` plus a link to the
   delivery state machine in `docs/domain.md`
4. Quickstart
5. Demo: the terminal GIF, the script, and the Bruno collection with setup in three steps
6. API at a glance (one screenshot plus a link to `/docs`)
7. Design highlights: one line per key ADR with a link
8. Logs, metrics, troubleshooting (kept, shortened)
9. Docs map and non-goals

The README links to `docs/`; it does not copy content. The only duplicated piece is the overview
diagram, so the README shows a picture without a click.

### D7. Visual assets

- Location: `docs/assets/`, named `demo-run.gif`, `swagger-ui.png`, `delivery-attempts.png`,
  `bruno-demo.png`.
- Budget: GIF ≤ 5 MB (crop to the terminal, about 10 fps, speed up the waits). Each PNG ≤ 500 KB.
- Content: fictitious data only (the `product.md` sample payload). No admin key, ingest token or
  `Authorization` header may be visible. Do not open Swagger's "Authorize" dialog while recording.
- Recording is a **manual task for the developer**. Suggested tool on Windows: ScreenToGif. Every
  image gets alt text in the README.

### D8. ADR and docs review

For each ADR 0001–0014, check:

1. The decision still matches the code.
2. Statements in the future tense are now true.
3. Links resolve.
4. The Consequences section mentions anything learned during implementation.

Fix facts in place. A changed *decision* would need a new superseding ADR. None is expected; if
one turns up, stop and ask. Add `docs/decisions/README.md` with one table row per ADR (number,
title, one-line summary).

Run the same pass over `docs/*.md`, against the rule in `docs/README.md`: use the present tense
for anything implemented. Mark `polish-docs-and-demo` 🟨 in the roadmap now and ✅ on archive.

## Risks / Trade-offs

- [The regex `.bru` reader breaks if Bruno changes its file format, for example the newer YAML
  collection format] → An unrecognized request file fails the test loudly. Keep the collection in
  the `.bru` format, and note that in `bruno/README` or `docs/dev-environment.md`.
- [The GIF and screenshots go stale when responses change] → Acceptable for a portfolio snapshot.
  The README states which version they were captured on.
- [A Bruno secret variable can be committed by mistake as a plain var] → The credential test (D4)
  fails CI.
- [Demo steps 5–6 depend on time: retries take about 90 seconds] → The demo request docs say to
  re-send "get delivery" until `dead_letter`, and give the expected duration with
  `.env.example` settings.
- [`httpbin` URLs need `ALLOW_PRIVATE_DESTINATIONS=true`] → Already the case for the script. The
  demo folder's docs say it explicitly.

## Migration Plan

Docs and tooling only: nothing to deploy and no data migration. To roll back, revert the commit.
After pulling, developers run `docker compose up -d` once so the new `bruno/` mount takes effect.
No rebuild is needed.

## Open Questions

None blocking. If the ADR review finds a decision that no longer holds, it is raised with the
developer before any ADR is rewritten.
