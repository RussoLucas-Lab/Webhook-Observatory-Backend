# CLAUDE.md — Webhook Observatory (backend)

Webhook Observatory receives webhooks on unique URLs, stores them for inspection, and forwards them
to configured HTTP destinations with retries, a dead-letter state and manual replay.

This repository is **the backend only** (REST API + worker). The frontend lives in a separate
repository and talks to this API through its OpenAPI contract.

> Guiding principle: a small, coherent, secure and demonstrable system beats more technology.
> Do not add infrastructure (Redis, brokers, extra services) unless an approved OpenSpec change asks for it.

---

## 1. Where knowledge lives

| What | Where | Notes |
|---|---|---|
| Why / how (product, architecture, decisions) | `docs/` | Start at `docs/README.md` |
| What the system does (behavior, source of truth) | `openspec/specs/` | Updated only by archiving changes |
| Work in progress | `openspec/changes/<change>/` | proposal, design, tasks, delta specs |
| Architecture decisions | `docs/decisions/NNNN-*.md` | Short ADRs |
| Session memory (gotchas, discoveries, handoffs) | Engram (MCP) | Not a replacement for ADRs or specs |

If `docs/` and `openspec/specs/` disagree about behavior, **specs win** and the doc must be fixed.
If code and specs disagree, stop and ask.

Read before working on a topic:

- New feature → `docs/roadmap.md` + `docs/architecture.md`
- Database work → `docs/data-model.md`
- Endpoints → `docs/api.md`
- Worker / retries → `docs/reliability.md`
- Anything touching tokens, secrets, URLs or payloads → `docs/security.md`

---

## 2. Stack

- Python 3.13, FastAPI, Pydantic v2, pydantic-settings
- SQLAlchemy 2.x (async, asyncpg) + Alembic
- PostgreSQL 17 — **the only stateful dependency**. It is also the job queue (`SELECT … FOR UPDATE SKIP LOCKED`).
- HTTPX (outbound deliveries), `cryptography` (Fernet for stored secrets)
- uv (dependencies, `uv.lock` committed), Ruff (lint + format), pytest + pytest-asyncio, respx
- Docker Compose for everything local: `api`, `worker`, `db`, `httpbin` (demo destination)

Not in scope until an OpenSpec change says otherwise: Redis, Celery, OpenTelemetry, rate limiting,
multi-tenancy/workspaces, user accounts.

---

## 3. Commands

The developer works on Windows/PowerShell with Docker Desktop. **No Makefile** — use plain commands.

```powershell
docker compose up -d --build                     # start api, worker, db, httpbin
docker compose logs -f api worker                # follow logs
docker compose run --rm api alembic upgrade head # apply migrations
docker compose run --rm api alembic revision --autogenerate -m "short message"
docker compose run --rm api pytest               # run tests (uses the test database)
docker compose run --rm api ruff check . --fix
docker compose run --rm api ruff format .
uv add <package>                                 # add dependency (then rebuild the image)
```

API docs: http://localhost:8000/docs — demo destination: http://localhost:8080 (go-httpbin).

---

## 4. Workflow: OpenSpec (SDD)

Every non-trivial change follows the OpenSpec loop:

1. `/opsx:explore` — optional, think through options before writing anything.
2. `/opsx:propose <change-name>` — creates `openspec/changes/<change-name>/` with proposal, delta specs, design, tasks.
3. **The developer reviews and approves the proposal before any code is written.**
4. `/opsx:apply` — implement tasks one by one, checking them off.
5. `/opsx:archive` — merge delta specs into `openspec/specs/` once tests pass.

Rules:

- Change names come from `docs/roadmap.md` (kebab-case, verb first: `capture-events`, `add-replay`).
- One change = one coherent slice that can be demoed and tested. Prefer small changes.
- Specs describe behavior (requirements + GIVEN/WHEN/THEN scenarios), not implementation.
- Each scenario in a spec should map to at least one test.
- Trivial fixes (typos, lint, a failing test caused by an obvious bug) don't need a change.
- If a change introduces a design decision worth remembering, add an ADR in `docs/decisions/`.

---

## 5. Working with the developer

The developer is building this project to **learn backend engineering**, not to have it built for him.

- Explain the *why* of non-obvious choices (transactions, locking, retries, security) in a few sentences.
- Keep tasks small enough to review. Show the plan before large edits.
- When there are real trade-offs, present 2–3 options with a recommendation and let him decide.
- Don't silently expand scope. Note ideas as "possible future change" instead.
- Conversation may be in Spanish; **code, docs, specs, commits and identifiers are in English**.

---

## 6. Memory: Engram

Engram (MCP server, `mem_*` tools) keeps context between sessions.

**At session start**

1. `mem_current_project` to confirm the project.
2. `mem_context` to recover the last session summary and recent work.
3. `mem_search` before revisiting a topic that may already have a decision or known bug.

**During the session — save with `mem_save` when:**

- a bug is fixed (cause + fix), a non-obvious gotcha is discovered, a convention is agreed,
  or configuration changes;
- *not* for raw tool output, routine edits, or anything already captured in specs/ADRs.

Use a short searchable title and this body:

```markdown
**What**: …
**Why**: …
**Where**: files / change name
**Learned**: …
```

Use stable topic keys and update them instead of creating duplicates, e.g.
`architecture/delivery-queue`, `architecture/auth`, `conventions/testing`, `bugs/<short-name>`,
`changes/<change-name>`.

**Before ending a session (or before context compaction):** `mem_session_summary` with goal,
completed work, current OpenSpec change + pending tasks, next steps, and relevant files.

Durable design decisions belong in an ADR; Engram may store a pointer to it.

---

## 7. Code conventions

- Layout by feature: `app/<feature>/{router,schemas,service,models}.py`. Routers are thin; logic lives in services.
- Fully typed code. Pydantic models for every request/response. No `dict` payloads in route signatures.
- Async everywhere in the API (`AsyncSession`). One session per request via dependency.
- **Never hold a DB transaction open during an outbound HTTP call.**
- Timestamps: `TIMESTAMPTZ`, UTC, ISO 8601 in responses. IDs: UUID.
- Errors: RFC 9457 `application/problem+json` through a single exception handler.
- Pagination: cursor-based, `limit` default 50, max 200.
- Config only via `app/config.py` (pydantic-settings). No `os.getenv` scattered around.
- Every schema change has an Alembic migration; review autogenerated migrations by hand.
- Conventional Commits (`feat:`, `fix:`, `docs:`, `test:`, `refactor:`, `chore:`).

---

## 8. Security guardrails (always apply)

- Never log or return: ingest tokens, admin API key, HMAC secrets, destination credentials,
  `Authorization`/`Cookie` headers, or full payloads.
- Ingest tokens are stored as SHA-256 hashes and shown once. Compare secrets with `hmac.compare_digest`.
- HMAC is verified over the **raw body bytes**, never re-serialized JSON.
- Outbound requests: only http/https, no embedded credentials, no redirects, resolve DNS and reject
  non-public IPs (unless `ALLOW_PRIVATE_DESTINATIONS=true` in local dev). See `docs/security.md`.
- Enforce size limits on inbound bodies and stored response excerpts.
- `.env` is never committed; `.env.example` holds fake values only.

---

## 9. Definition of Done

A task/change is done when: acceptance scenarios pass as tests, Ruff is clean, migrations exist for
schema changes, OpenAPI reflects the endpoints, no secrets leak into logs/responses, and the OpenSpec
change is archived.
