## Why

Every roadmap change up to `add-retention` is implemented, but the repository does not yet present
itself well. The README is a run-book with no picture of the system. The only way to explore the
API by hand is Swagger UI or the scripted demo, and some docs still describe implemented features
in the future tense. This is the last roadmap change, so the project should end demoable and
self-explanatory to someone who opens the GitHub page cold.

## What Changes

- **README rewrite**: a short pitch, a feature list, a Mermaid architecture diagram (rendered by
  GitHub), quickstart, the demo (script, Bruno collection and a recorded GIF), "design highlights"
  that link to the ADRs, and explicit non-goals. The existing run, logs, metrics and
  troubleshooting content stays, but is tightened.
- **Bruno request collection** in `bruno/`: one request per API operation, grouped by feature,
  plus a `demo/` folder that walks the V1 demo scenario from `docs/product.md` step by step and
  passes ids and the ingest token between requests through runtime variables. The admin key and
  ingest token are Bruno *secret* variables, so their values never land in committed files.
- **Collection coverage test**: a unit test (no database) that compares the collection against
  `app.openapi()`. It fails when an API operation has no request, when a request points at a path
  or method that does not exist, or when a committed `.bru` file contains a literal credential.
- **Visuals**, recorded by the developer and stored under `docs/assets/`: Swagger UI, a delivery's
  attempt history, the Bruno demo folder, and one terminal GIF of `scripts/v1_demo.py`. All use
  fictitious data, and no key or token is visible.
- **Docs and ADR review**: check ADR-0001 to ADR-0014 against the code and fix any drift. Add
  `docs/decisions/README.md` as an ADR index. Fix stale statements (for example the
  "Simplifications" table in `docs/README.md` still calls `/metrics` "later"), switch implemented
  features from "will" to the present tense, and mark the roadmap.

## Capabilities

### New Capabilities
- `demo-tooling`: the repository ships a request collection that covers every API operation and
  contains no credentials; automated tests enforce both.

### Modified Capabilities
_None._ No runtime behavior of the API or the worker changes.

## Non-goals

- No change to endpoints, schemas, the worker or migrations.
- Running Bruno in CI (`bru run` against a live stack). Possible future change.
- Frontend screenshots (the frontend is a separate repository).
- A hosted or public demo deployment.
- New ADRs, unless the review finds an undocumented decision.

## Impact

- **New files**: `bruno/**` (collection, environment, requests),
  `tests/unit/test_request_collection.py`, `docs/decisions/README.md`, `docs/assets/*` (PNG/GIF).
- **Changed docs**: `README.md`, `docs/README.md`, `docs/roadmap.md`, `docs/product.md` (link to
  the collection), `docs/dev-environment.md` (how to install and open Bruno), and any ADR or doc
  where the review finds drift.
- **Code**: none in `app/`. One new test module, which runs in the existing pytest and CI job.
- **Dependencies**: none in the project. Bruno is an optional desktop app for the developer.
- **Docker**: the image does not include `bruno/`, since the Dockerfile copies only `app/`,
  `migrations/` and `alembic.ini`. For `docker compose run --rm api pytest` to see it, `compose.yaml`
  gains a read-only `./bruno:/app/bruno:ro` mount on the `api` service, like the existing
  `tests/` mount.
