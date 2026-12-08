# Domain

## Glossary

| Term | Meaning |
|---|---|
| **Project** | Groups ingest endpoints and destinations. Top-level resource (no workspaces). |
| **Ingest endpoint** | A unique URL `/ingest/{token}` that accepts webhooks for a project. Has a status and optional HMAC/dedup settings. |
| **Ingest token** | High-entropy random secret in the ingest URL. Stored only as a SHA-256 hash. |
| **Event** | One accepted inbound request. Immutable once stored. A duplicate request is not an event. |
| **Destination** | An HTTP URL that receives forwarded events. Belongs to a project. |
| **Route (link)** | Association endpoint ↔ destination. Decides where new events go. |
| **Delivery** | The logical job "send event E to destination D". Has a state and many attempts. |
| **Attempt** | One concrete HTTP try of a delivery, with its outcome. |
| **Lease** | Time-limited claim on a delivery by a worker (`lease_expires_at`). |
| **Dead letter** | Terminal failure state of a delivery that needs human attention. |
| **Replay** | A new delivery created manually from an existing event to a chosen destination. Never mutates the original. |

## Business rules

1. An accepted event is **immutable**. Replays create new deliveries; nothing rewrites the event.
2. `202 Accepted` is returned **only after** the transaction storing the event (and its deliveries) commits.
3. Each (event, active linked destination) produces exactly one automatic delivery at ingest time.
   Replays are extra deliveries and don't count here. A duplicate request creates none.
4. A delivery has many attempts but **at most one in flight** at a time (enforced by the lease).
5. Automatic attempts follow the destination's policy, **snapshotted** on the delivery at creation
   (`max_attempts`), so later edits to the destination don't change in-flight deliveries.
6. A disabled destination receives no new deliveries (a replay to it is refused); its existing
   pending deliveries **pause**
   (the worker doesn't claim them) until it is re-enabled or they are cancelled.
7. Linking/unlinking destinations never alters historical events or deliveries.
8. Dead-lettered deliveries keep their event and all attempts; the way forward is a replay.
9. A revoked endpoint stops accepting requests immediately; its events are kept until retention.
10. Logs never contain secrets or full payloads.

## Delivery state machine

```mermaid
stateDiagram-v2
    [*] --> pending: created (ingest or replay)
    pending --> processing: worker claims
    retry_scheduled --> processing: worker claims (next_attempt_at reached)
    processing --> retry_scheduled: lease expired (attempt = abandoned)
    processing --> succeeded: 2xx
    processing --> retry_scheduled: retryable error and attempts left
    processing --> dead_letter: non-retryable error, or no attempts left
    pending --> cancelled: operator cancels
    retry_scheduled --> cancelled: operator cancels
    succeeded --> [*]
    dead_letter --> [*]
    cancelled --> [*]
```

`dead_letter_reason` explains terminal failures:

| Reason | When |
|---|---|
| `max_attempts_exhausted` | Retryable errors, or an expired lease, on the last allowed attempt (`attempt_count == max_attempts`) |
| `non_retryable_response` | e.g. `400`, `401`, `403`, `404`, `422`, or a `3xx` (redirects are not followed) |
| `destination_rejected` | The destination cannot be sent to as configured: its URL fails safety validation at send time (e.g. now resolves to a private IP), or its auth header cannot be decrypted |
| `retries_not_enabled` | Historical: retryable error before retries existed (`deliver-events`). No longer produced; old rows keep it |

## Endpoint states

`active` → `disabled` → `active` (reversible). `active|disabled` → `revoked` (final).
Unknown, disabled and revoked tokens all get the same `404` response (no information leak).

## Destination states

`active` ↔ `disabled`. Deleting a destination with deliveries is not allowed; disable it instead.
