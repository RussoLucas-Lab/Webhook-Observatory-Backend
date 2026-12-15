# Webhook Observatory — Knowledge Base

This folder explains **why** the backend is built the way it is and **how** its parts fit together.
The **behavior** of the system (requirements and scenarios) lives in `openspec/specs/` once changes
are archived; these docs should not duplicate it in detail.

## Index

| Doc | Read it when… |
|---|---|
| [product.md](product.md) | You need the vision, scope, what is in/out, and the demo scenario |
| [domain.md](domain.md) | You need the vocabulary, business rules and the delivery state machine |
| [architecture.md](architecture.md) | You need components, flows (ingest, delivery) and the Postgres-as-queue design |
| [data-model.md](data-model.md) | You touch tables, indexes or migrations |
| [api.md](api.md) | You add or change endpoints |
| [reliability.md](reliability.md) | You work on the worker, retries, leases, idempotency, DLQ, replay |
| [security.md](security.md) | You touch auth, tokens, secrets, HMAC, outbound URLs or payload storage |
| [observability.md](observability.md) | You add logs or metrics |
| [testing.md](testing.md) | You write tests or need the Definition of Done |
| [dev-environment.md](dev-environment.md) | You set up the machine: Docker, uv, OpenSpec, Engram |
| [roadmap.md](roadmap.md) | You start a new OpenSpec change (names, scope, order) |
| [decisions/README.md](decisions/README.md) | You want the reasoning behind a key decision: the index of all ADRs |
| [deployment.md](deployment.md) | Deploying the public demo and checking it |

## How docs, specs and memory relate

```
docs/            → why & how (stable, human-curated)
docs/decisions/  → one file per important decision (ADR)
openspec/specs/  → what the system does today (source of truth for behavior)
openspec/changes → what we are changing right now
Engram           → session-to-session working memory (gotchas, handoffs)
```

Update rules:

- A new design decision → new ADR (and update the affected doc if needed).
- A behavior change → OpenSpec change; update docs only if architecture/rules changed.
- Docs describing *planned* behavior use "will"; once implemented, say so in the roadmap.

## Simplifications vs. the original product document

The original proposal was intentionally trimmed to keep the project small:

| Original idea | Decision for now | See |
|---|---|---|
| Redis Streams + Transactional Outbox + dispatcher | PostgreSQL `deliveries` table is the queue (SKIP LOCKED + leases) | ADR-0001 |
| Workspaces, multi-tenant isolation | Single admin API key, no workspaces | ADR-0003 |
| OpenTelemetry + Prometheus from V1.5 | Structured JSON logs and a Prometheus `/metrics` (no Prometheus server in Compose); OpenTelemetry is a possible future change | observability.md |
| Manual retry endpoint + replay | Replay only (creates a new delivery) | reliability.md |
| Replay with edited payload | Replay with the original payload only | reliability.md |
| Rate limiting, quotas, audit log | Future changes | roadmap.md |
| Provider-specific signature formats | Generic `hmac-sha256` over raw body | security.md |

Redis Streams and OpenTelemetry remain good *learning* changes once the core works.
