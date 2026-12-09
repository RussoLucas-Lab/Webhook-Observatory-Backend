"""Claim due deliveries (transaction 1) and record the result (transaction 2). See ADR-0008.

No transaction is open while a request is in flight: the claim is committed first, the result is
written afterwards. Transaction 1 first recovers deliveries whose lease expired (ADR-0009).

Lock order, everywhere: the delivery row first, then its attempt row. Two transactions taking
them in opposite orders could deadlock.
"""

import uuid
from dataclasses import dataclass

from sqlalchemy import func, insert, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.deliveries.models import AttemptOutcome, Delivery, DeliveryAttempt, DeliveryStatus
from app.destinations.models import Destination
from app.events.models import Event
from app.worker.results import CODE_LEASE_EXPIRED, ERROR_MESSAGES, AttemptResult
from app.worker.retry import REASON_MAX_ATTEMPTS_EXHAUSTED, Decision

# `FOR UPDATE OF d` locks only the delivery rows, so a destination PATCH is not blocked by a claim.
# `SKIP LOCKED` gives concurrent claimers disjoint batches without waiting for each other.
# The status condition is the one of the partial index `ix_deliveries_due`.
_CLAIM = text(
    """
    WITH due AS (
        SELECT d.id
        FROM deliveries d
        JOIN destinations dst ON dst.id = d.destination_id AND dst.status = 'active'
        WHERE d.status IN ('pending', 'retry_scheduled') AND d.next_attempt_at <= now()
        ORDER BY d.next_attempt_at, d.id
        LIMIT :batch_size
        FOR UPDATE OF d SKIP LOCKED
    )
    UPDATE deliveries d
    SET status = 'processing',
        attempt_count = d.attempt_count + 1,
        lease_expires_at = now() + make_interval(secs => CAST(:lease_seconds AS double precision)),
        updated_at = now()
    FROM due
    WHERE d.id = due.id
    RETURNING d.id, d.attempt_count, d.max_attempts
    """
)

# A lease that ran out means the owner died, stalled or could not write its result. Nobody knows
# whether the destination got the request, so the attempt counts and the delivery is tried again
# (or dead-lettered if that was the last one). `SKIP LOCKED`: two workers never recover the same
# row and never queue behind each other. Destination status does not matter here.
_RECOVER_EXPIRED = text(
    """
    WITH expired AS (
        SELECT d.id, d.attempt_count, (d.attempt_count >= d.max_attempts) AS exhausted
        FROM deliveries d
        WHERE d.status = 'processing' AND d.lease_expires_at < now()
        FOR UPDATE SKIP LOCKED
    ),
    abandoned AS (
        UPDATE delivery_attempts a
        SET outcome = 'abandoned',
            finished_at = now(),
            error_code = :error_code,
            error_message = :error_message
        FROM expired e
        WHERE a.delivery_id = e.id
          AND a.attempt_number = e.attempt_count
          AND a.outcome = 'in_progress'
    )
    UPDATE deliveries d
    SET status = CAST(
            CASE WHEN e.exhausted THEN 'dead_letter' ELSE 'retry_scheduled' END
            AS delivery_status
        ),
        dead_letter_reason = CASE WHEN e.exhausted THEN CAST(:exhausted_reason AS varchar) END,
        completed_at = CASE WHEN e.exhausted THEN now() END,
        next_attempt_at = CASE WHEN e.exhausted THEN d.next_attempt_at ELSE now() END,
        lease_expires_at = NULL,
        last_error_code = :error_code,
        updated_at = now()
    FROM expired e
    WHERE d.id = e.id
    RETURNING d.id, d.event_id, d.attempt_count, d.status
    """
)


@dataclass(frozen=True)
class Job:
    """One claimed delivery with everything needed to send it."""

    delivery_id: uuid.UUID
    event_id: uuid.UUID
    attempt_number: int
    # The delivery's snapshot, not the destination's current value.
    max_attempts: int
    body: bytes
    content_type: str | None
    url: str
    timeout_ms: int
    auth_header_name: str | None
    auth_header_value_encrypted: bytes | None


@dataclass(frozen=True)
class Recovered:
    """A delivery taken back from an expired lease."""

    delivery_id: uuid.UUID
    event_id: uuid.UUID
    attempt_number: int
    status: DeliveryStatus  # retry_scheduled | dead_letter


@dataclass(frozen=True)
class Batch:
    """What one run of transaction 1 did."""

    jobs: list[Job]
    recovered: list[Recovered]


async def recover_expired(session: AsyncSession) -> list[Recovered]:
    rows = await session.execute(
        _RECOVER_EXPIRED,
        {
            "error_code": CODE_LEASE_EXPIRED,
            "error_message": ERROR_MESSAGES[CODE_LEASE_EXPIRED],
            "exhausted_reason": REASON_MAX_ATTEMPTS_EXHAUSTED,
        },
    )
    return [
        Recovered(row.id, row.event_id, row.attempt_count, DeliveryStatus(row.status))
        for row in rows
    ]


async def claim_in_transaction(session: AsyncSession, batch_size: int, lease_seconds: int) -> Batch:
    """Recover and claim without committing: the caller owns the transaction (and the locks)."""
    # First, so that the claim below already sees what was just given back to the queue.
    recovered = await recover_expired(session)
    claimed = (
        await session.execute(
            _CLAIM, {"batch_size": batch_size, "lease_seconds": float(lease_seconds)}
        )
    ).all()
    if not claimed:
        return Batch([], recovered)
    attempt_numbers = {row.id: row.attempt_count for row in claimed}
    max_attempts = {row.id: row.max_attempts for row in claimed}
    # The attempt row exists from the claim on: history shows it even if the worker dies.
    await session.execute(
        insert(DeliveryAttempt),
        [
            {
                "id": uuid.uuid4(),
                "delivery_id": delivery_id,
                "attempt_number": number,
                "outcome": AttemptOutcome.IN_PROGRESS,
            }
            for delivery_id, number in attempt_numbers.items()
        ],
    )
    # The destination's *current* URL and auth are used, so fixing a URL fixes later attempts.
    context = await session.execute(
        select(
            Delivery.id,
            Delivery.event_id,
            Event.raw_body,
            Event.content_type,
            Destination.url,
            Destination.timeout_ms,
            Destination.auth_header_name,
            Destination.auth_header_value_encrypted,
        )
        .join(Event, Event.id == Delivery.event_id)
        .join(Destination, Destination.id == Delivery.destination_id)
        .where(Delivery.id.in_(attempt_numbers))
    )
    jobs = [
        Job(
            delivery_id=row.id,
            event_id=row.event_id,
            attempt_number=attempt_numbers[row.id],
            max_attempts=max_attempts[row.id],
            body=row.raw_body,
            content_type=row.content_type,
            url=row.url,
            timeout_ms=row.timeout_ms,
            auth_header_name=row.auth_header_name,
            auth_header_value_encrypted=row.auth_header_value_encrypted,
        )
        for row in context
    ]
    return Batch(jobs, recovered)


async def claim_batch(session: AsyncSession, batch_size: int, lease_seconds: int) -> Batch:
    """Transaction 1. When this returns, the claims are durable and no lock is held."""
    batch = await claim_in_transaction(session, batch_size, lease_seconds)
    await session.commit()
    return batch


async def finish(
    session: AsyncSession, job: Job, result: AttemptResult, decision: Decision
) -> bool:
    """Transaction 2. `False` when the claim was lost and the delivery was left untouched.

    The delivery is updated only if it is still `processing` for this attempt number (the fencing
    token), so a worker that stalled past its lease cannot overwrite what happened since. Its own
    attempt row is finished either way: a late real result replaces an `abandoned` mark.
    """
    values: dict[str, object] = {
        "status": decision.status,
        "lease_expires_at": None,
        "updated_at": func.now(),
        "last_error_code": result.error_code,
        "dead_letter_reason": decision.dead_letter_reason,
    }
    if decision.delay_seconds is None:
        values["completed_at"] = func.now()
    else:
        # The database clock, which is also the one the claim compares against.
        values["next_attempt_at"] = func.now() + func.make_interval(
            0, 0, 0, 0, 0, 0, decision.delay_seconds
        )
    updated = await session.execute(
        update(Delivery)
        .where(
            Delivery.id == job.delivery_id,
            Delivery.status == DeliveryStatus.PROCESSING,
            Delivery.attempt_count == job.attempt_number,
        )
        .values(values)
    )
    await session.execute(
        update(DeliveryAttempt)
        .where(
            DeliveryAttempt.delivery_id == job.delivery_id,
            DeliveryAttempt.attempt_number == job.attempt_number,
            DeliveryAttempt.outcome.in_([AttemptOutcome.IN_PROGRESS, AttemptOutcome.ABANDONED]),
        )
        .values(
            outcome=result.outcome,
            http_status=result.http_status,
            error_code=result.error_code,
            error_message=result.error_message,
            response_excerpt=result.excerpt,
            finished_at=func.now(),
            duration_ms=result.duration_ms,
        )
    )
    await session.commit()
    return updated.rowcount == 1
