"""Event operations: storing at ingest, reading for the admin API."""

import base64
from typing import Any
from uuid import UUID

from sqlalchemy import Row, Select, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from app.deliveries import service as deliveries
from app.endpoints.models import EndpointStatus, IngestEndpoint
from app.events.models import Event
from app.events.schemas import EventDetail, EventFilters, EventSummary
from app.pagination import Cursor, Page, PageParams, build_page, paginate

# Only these are read for a list: never the (possibly large) body, headers or query.
_SUMMARY_COLUMNS = (
    Event.id,
    Event.endpoint_id,
    IngestEndpoint.project_id,
    Event.method,
    Event.content_type,
    Event.body_size,
    Event.source_ip,
    Event.received_at,
)


# One delivery per active destination linked to the endpoint, in the event's transaction: "event
# accepted" and "job enqueued" are one atomic fact. `max_attempts` is a snapshot. `FOR SHARE OF d`
# conflicts with the `FOR UPDATE` of a destination PATCH, so once a disable has returned no new
# delivery is created; two ingests do not block each other. No outbound I/O happens here.
_CREATE_DELIVERIES = text(
    """
    INSERT INTO deliveries (id, event_id, destination_id, status, max_attempts, next_attempt_at)
    SELECT gen_random_uuid(), :event_id, d.id, 'pending', d.max_attempts, now()
    FROM endpoint_destinations ed
    JOIN destinations d ON d.id = ed.destination_id
    WHERE ed.endpoint_id = :endpoint_id AND d.status = 'active'
    FOR SHARE OF d
    """
)


async def lookup_active_endpoint(session: AsyncSession, token_hash: str) -> UUID | None:
    """First ingest transaction. It is over when this returns.

    The caller then waits on the sender's network to read the body. Holding the transaction, and
    so a pooled connection, during that wait would let a few slow senders exhaust the pool.
    """
    row = (
        await session.execute(
            select(IngestEndpoint.id, IngestEndpoint.status).where(
                IngestEndpoint.token_hash == token_hash
            )
        )
    ).one_or_none()
    # Nothing was written: rollback just returns the connection to the pool.
    await session.rollback()
    if row is None or row.status != EndpointStatus.ACTIVE:
        return None
    return row.id


async def store_event(session: AsyncSession, event: Event) -> Event | None:
    """Second ingest transaction. `None` if the endpoint is no longer active.

    `FOR SHARE` conflicts with the `FOR UPDATE` of revoke and PATCH, so the two are serialised:
    either the revocation is seen here, or it waits until this event is committed. The foreign
    key alone would not do: it only checks that the endpoint row exists.
    """
    status = await session.scalar(
        select(IngestEndpoint.status)
        .where(IngestEndpoint.id == event.endpoint_id)
        .with_for_update(read=True)
    )
    if status != EndpointStatus.ACTIVE:
        await session.rollback()
        return None
    session.add(event)
    # Flush, not commit: the deliveries below must go in the same transaction, and the INSERT
    # returns `received_at`, set by the database.
    await session.flush()
    await session.execute(
        _CREATE_DELIVERIES, {"event_id": event.id, "endpoint_id": event.endpoint_id}
    )
    await session.commit()
    return event


def _with_project(*columns: InstrumentedAttribute[Any]) -> Select[Any]:
    # `project_id` is not copied into `events`: it is read from the endpoint.
    return select(*columns).join(IngestEndpoint, IngestEndpoint.id == Event.endpoint_id)


async def list_page(
    session: AsyncSession, filters: EventFilters, params: PageParams
) -> Page[EventSummary]:
    statement = _with_project(*_SUMMARY_COLUMNS)
    if filters.endpoint_id is not None:
        statement = statement.where(Event.endpoint_id == filters.endpoint_id)
    if filters.project_id is not None:
        statement = statement.where(IngestEndpoint.project_id == filters.project_id)
    if filters.from_ is not None:
        statement = statement.where(Event.received_at >= filters.from_)
    if filters.to is not None:
        statement = statement.where(Event.received_at < filters.to)

    rows = (await session.execute(paginate(statement, Event.received_at, Event.id, params))).all()
    return build_page(
        rows,
        params,
        to_item=EventSummary.model_validate,
        to_cursor=lambda row: Cursor(row.received_at, row.id),
    )


async def get_detail(session: AsyncSession, event_id: UUID) -> EventDetail | None:
    statement = _with_project(
        *_SUMMARY_COLUMNS, Event.headers, Event.query_params, Event.raw_body
    ).where(Event.id == event_id)
    row = (await session.execute(statement)).one_or_none()
    if row is None:
        return None

    body: str | None = None
    body_base64: str | None = None
    try:
        body = row.raw_body.decode("utf-8")
    except UnicodeDecodeError:
        body_base64 = base64.b64encode(row.raw_body).decode("ascii")
    return EventDetail(
        **EventSummary.model_validate(row).model_dump(),
        headers=row.headers,
        query_params=row.query_params,
        body=body,
        body_base64=body_base64,
        deliveries=await deliveries.list_for_event(session, event_id),
    )


async def get_body(session: AsyncSession, event_id: UUID) -> Row[tuple[bytes, str | None]] | None:
    statement = select(Event.raw_body, Event.content_type).where(Event.id == event_id)
    return (await session.execute(statement)).one_or_none()
