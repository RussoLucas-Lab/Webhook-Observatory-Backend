"""Deliveries and their attempts: reads, cancel and replay. Other writes are the worker's and
ingest's.
"""

import logging
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.deliveries.models import Delivery, DeliveryAttempt, DeliveryStatus
from app.deliveries.schemas import AttemptRead, DeliveryFilters, DeliveryRead
from app.destinations.models import Destination, DestinationStatus
from app.endpoints.models import IngestEndpoint
from app.events.models import Event
from app.pagination import Cursor, Page, PageParams, build_page, paginate

logger = logging.getLogger(__name__)

_CANCELLABLE = (DeliveryStatus.PENDING, DeliveryStatus.RETRY_SCHEDULED)


class NotCancellable(Exception):
    """The delivery is in flight or already finished."""

    def __init__(self, status: DeliveryStatus) -> None:
        super().__init__(status)
        self.status = status


async def cancel(session: AsyncSession, delivery_id: UUID) -> DeliveryRead | None:
    """`None` for an unknown delivery. Cancelling a cancelled delivery changes nothing."""
    # The row lock settles the race with a claim: if the worker has it, we wait for its commit
    # and then see `processing`; if we have it, the worker's SKIP LOCKED passes it by.
    delivery = await session.get(Delivery, delivery_id, with_for_update=True)
    if delivery is None:
        return None
    if delivery.status in _CANCELLABLE:
        delivery.status = DeliveryStatus.CANCELLED
        delivery.completed_at = func.now()
        delivery.updated_at = func.now()
        await session.commit()
        # Load the timestamps the database just assigned.
        await session.refresh(delivery)
    elif delivery.status != DeliveryStatus.CANCELLED:
        raise NotCancellable(delivery.status)
    return DeliveryRead.model_validate(delivery)


class EventNotFound(Exception):
    pass


class DestinationNotInProject(Exception):
    """Unknown, or another project's: for this event there is no difference."""


class DestinationDisabled(Exception):
    pass


async def replay(session: AsyncSession, event_id: UUID, destination_id: UUID) -> DeliveryRead:
    """Queue a new delivery of a stored event. Nothing is sent here: that is the worker's job."""
    # Not the whole event: the body can be 1 MiB and the worker reads it when it claims.
    project_id = await session.scalar(
        select(IngestEndpoint.project_id)
        .join(Event, Event.endpoint_id == IngestEndpoint.id)
        .where(Event.id == event_id)
        # FOR KEY SHARE until the commit below: retention skips an event we hold, and if it got
        # there first we wait and find no row. See app/worker/retention.py and ADR-0014.
        .with_for_update(read=True, key_share=True, of=Event)
    )
    if project_id is None:
        await session.rollback()
        raise EventNotFound
    # FOR SHARE, as ingest does: a concurrent disable (which locks FOR UPDATE) either waits for
    # this commit or makes us wait and then see `disabled`. Replays do not block each other.
    destination = await session.get(Destination, destination_id, with_for_update={"read": True})
    if destination is None or destination.project_id != project_id:
        await session.rollback()
        raise DestinationNotInProject
    if destination.status != DestinationStatus.ACTIVE:
        await session.rollback()
        raise DestinationDisabled
    delivery = Delivery(
        event_id=event_id,
        destination_id=destination_id,
        max_attempts=destination.max_attempts,
        is_replay=True,
    )
    session.add(delivery)
    await session.commit()
    await session.refresh(delivery)
    logger.info(
        "delivery.replay_created",
        extra={
            "delivery_id": delivery.id,
            "event_id": event_id,
            "destination_id": destination_id,
        },
    )
    return DeliveryRead.model_validate(delivery)


async def list_page(
    session: AsyncSession, filters: DeliveryFilters, params: PageParams
) -> Page[DeliveryRead]:
    statement = select(Delivery)
    if filters.event_id is not None:
        statement = statement.where(Delivery.event_id == filters.event_id)
    if filters.destination_id is not None:
        statement = statement.where(Delivery.destination_id == filters.destination_id)
    if filters.status is not None:
        statement = statement.where(Delivery.status == filters.status)

    rows = (
        await session.scalars(paginate(statement, Delivery.created_at, Delivery.id, params))
    ).all()
    return build_page(
        rows,
        params,
        to_item=DeliveryRead.model_validate,
        to_cursor=lambda delivery: Cursor(delivery.created_at, delivery.id),
    )


async def get(session: AsyncSession, delivery_id: UUID) -> DeliveryRead | None:
    delivery = await session.get(Delivery, delivery_id)
    return None if delivery is None else DeliveryRead.model_validate(delivery)


async def list_attempts(session: AsyncSession, delivery_id: UUID) -> list[AttemptRead] | None:
    """`None` for an unknown delivery, so the router can answer 404 rather than an empty list."""
    if await session.get(Delivery, delivery_id) is None:
        return None
    rows = await session.scalars(
        select(DeliveryAttempt)
        .where(DeliveryAttempt.delivery_id == delivery_id)
        .order_by(DeliveryAttempt.attempt_number)
    )
    return [AttemptRead.model_validate(row) for row in rows]


async def list_for_event(session: AsyncSession, event_id: UUID) -> list[DeliveryRead]:
    """Oldest first. Bounded in practice by the event's routes (plus replays)."""
    rows = await session.scalars(
        select(Delivery)
        .where(Delivery.event_id == event_id)
        .order_by(Delivery.created_at, Delivery.id)
    )
    return [DeliveryRead.model_validate(row) for row in rows]
