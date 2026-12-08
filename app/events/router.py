"""Event routes. Mounted under `/api/v1` by `app.api`, which adds authentication."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.exceptions import RequestValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deliveries import service as deliveries_service
from app.deliveries.schemas import DeliveryRead, ReplayCreate
from app.events import service
from app.events.schemas import EventDetail, EventFilters, EventSummary
from app.pagination import Page, PageQuery

router = APIRouter(prefix="/events", tags=["events"])

Session = Annotated[AsyncSession, Depends(get_session)]


def _not_found() -> HTTPException:
    return HTTPException(404, "Event not found.")


@router.get("", response_model=Page[EventSummary])
async def list_events(
    filters: Annotated[EventFilters, Depends()], params: PageQuery, session: Session
) -> Page[EventSummary]:
    return await service.list_page(session, filters, params)


@router.get("/{event_id}", response_model=EventDetail)
async def get_event(event_id: UUID, session: Session) -> EventDetail:
    event = await service.get_detail(session, event_id)
    if event is None:
        raise _not_found()
    return event


@router.post(
    "/{event_id}/replay",
    status_code=201,
    response_model=DeliveryRead,
    responses={
        404: {"description": "Event not found."},
        409: {"description": "The destination is disabled."},
        422: {"description": "Invalid request, or no such destination in the event's project."},
    },
)
async def replay_event(event_id: UUID, data: ReplayCreate, session: Session) -> DeliveryRead:
    """Create a new delivery of the stored event to one destination."""
    try:
        return await deliveries_service.replay(session, event_id, data.destination_id)
    except deliveries_service.EventNotFound:
        raise _not_found() from None
    except deliveries_service.DestinationNotInProject:
        error = {
            "type": "value_error",
            "loc": ("body", "destination_id"),
            "msg": "Destination not found in the event's project.",
        }
        raise RequestValidationError([error]) from None
    except deliveries_service.DestinationDisabled:
        raise HTTPException(
            409, "Destination is disabled and cannot receive new deliveries."
        ) from None


@router.get(
    "/{event_id}/body",
    response_class=Response,
    responses={200: {"content": {"*/*": {"schema": {"type": "string", "format": "binary"}}}}},
)
async def get_event_body(event_id: UUID, session: Session) -> Response:
    """The stored bytes, under the sender's `Content-Type`."""
    row = await service.get_body(session, event_id)
    if row is None:
        raise _not_found()
    return Response(
        content=row.raw_body,
        headers={
            # As a header, not `media_type=`: that appends a charset to `text/*`.
            "content-type": row.content_type or "application/octet-stream",
            # The bytes are attacker-controlled: never let a browser run them in our origin.
            "x-content-type-options": "nosniff",
            "content-disposition": f'attachment; filename="{event_id}.bin"',
            "content-security-policy": "sandbox",
        },
    )
