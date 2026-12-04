"""Claim due deliveries (transaction 1) and record the result (transaction 2). See ADR-0008.

No transaction is open while a request is in flight: the claim is committed first, the result is
written afterwards.
"""

import uuid
from dataclasses import dataclass

from sqlalchemy import func, insert, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.deliveries.models import AttemptOutcome, Delivery, DeliveryAttempt, DeliveryStatus
from app.destinations.models import Destination
from app.events.models import Event
from app.worker.results import AttemptResult, delivery_outcome

# `FOR UPDATE OF d` locks only the delivery rows, so a destination PATCH is not blocked by a claim.
# `SKIP LOCKED` gives concurrent claimers disjoint batches without waiting for each other.
# `add-retries-and-dead-letter` extends the status condition (retry_scheduled, expired leases).
_CLAIM = text(
    """
    WITH due AS (
        SELECT d.id
        FROM deliveries d
        JOIN destinations dst ON dst.id = d.destination_id AND dst.status = 'active'
        WHERE d.status = 'pending' AND d.next_attempt_at <= now()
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
    RETURNING d.id, d.attempt_count
    """
)


@dataclass(frozen=True)
class Job:
    """One claimed delivery with everything needed to send it."""

    delivery_id: uuid.UUID
    event_id: uuid.UUID
    attempt_number: int
    body: bytes
    content_type: str | None
    url: str
    timeout_ms: int
    auth_header_name: str | None
    auth_header_value_encrypted: bytes | None


async def claim_in_transaction(
    session: AsyncSession, batch_size: int, lease_seconds: int
) -> list[Job]:
    """Claim without committing: the caller owns the transaction (and so the row locks)."""
    claimed = (
        await session.execute(
            _CLAIM, {"batch_size": batch_size, "lease_seconds": float(lease_seconds)}
        )
    ).all()
    if not claimed:
        return []
    attempt_numbers = {row.id: row.attempt_count for row in claimed}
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
    return [
        Job(
            delivery_id=row.id,
            event_id=row.event_id,
            attempt_number=attempt_numbers[row.id],
            body=row.raw_body,
            content_type=row.content_type,
            url=row.url,
            timeout_ms=row.timeout_ms,
            auth_header_name=row.auth_header_name,
            auth_header_value_encrypted=row.auth_header_value_encrypted,
        )
        for row in context
    ]


async def claim_batch(session: AsyncSession, batch_size: int, lease_seconds: int) -> list[Job]:
    """Transaction 1. When this returns, the claims are durable and no lock is held."""
    jobs = await claim_in_transaction(session, batch_size, lease_seconds)
    await session.commit()
    return jobs


async def finish(session: AsyncSession, job: Job, result: AttemptResult) -> bool:
    """Transaction 2. `False` when the claim was lost and the delivery was left untouched.

    The attempt row is always finished, for history. The delivery is updated only if it is still
    `processing` for this attempt number (the fencing token), so a worker that stalled past its
    lease cannot overwrite what a newer claim did.
    """
    await session.execute(
        update(DeliveryAttempt)
        .where(
            DeliveryAttempt.delivery_id == job.delivery_id,
            DeliveryAttempt.attempt_number == job.attempt_number,
            DeliveryAttempt.outcome == AttemptOutcome.IN_PROGRESS,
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
    status, reason = delivery_outcome(result)
    updated = await session.execute(
        update(Delivery)
        .where(
            Delivery.id == job.delivery_id,
            Delivery.status == DeliveryStatus.PROCESSING,
            Delivery.attempt_count == job.attempt_number,
        )
        .values(
            status=status,
            lease_expires_at=None,
            completed_at=func.now(),
            updated_at=func.now(),
            last_error_code=result.error_code,
            dead_letter_reason=reason,
        )
    )
    await session.commit()
    return updated.rowcount == 1
