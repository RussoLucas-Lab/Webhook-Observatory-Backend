"""Delivery routes. Mounted under `/api/v1` by `app.api`, which adds authentication."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deliveries import service
from app.deliveries.schemas import AttemptList, DeliveryFilters, DeliveryRead
from app.openapi import conflict, not_found
from app.pagination import Page, PageQuery

router = APIRouter(prefix="/deliveries", tags=["deliveries"])

Session = Annotated[AsyncSession, Depends(get_session)]


def _not_found() -> HTTPException:
    return HTTPException(404, "Delivery not found.")


@router.get("", response_model=Page[DeliveryRead])
async def list_deliveries(
    filters: Annotated[DeliveryFilters, Depends()], params: PageQuery, session: Session
) -> Page[DeliveryRead]:
    return await service.list_page(session, filters, params)


@router.get("/{delivery_id}", response_model=DeliveryRead, responses=not_found("Delivery"))
async def get_delivery(delivery_id: UUID, session: Session) -> DeliveryRead:
    delivery = await service.get(session, delivery_id)
    if delivery is None:
        raise _not_found()
    return delivery


@router.get("/{delivery_id}/attempts", response_model=AttemptList, responses=not_found("Delivery"))
async def list_delivery_attempts(delivery_id: UUID, session: Session) -> AttemptList:
    attempts = await service.list_attempts(session, delivery_id)
    if attempts is None:
        raise _not_found()
    return AttemptList(items=attempts)


@router.post(
    "/{delivery_id}/cancel",
    response_model=DeliveryRead,
    responses=not_found("Delivery") | conflict("The delivery is processing or already finished."),
)
async def cancel_delivery(delivery_id: UUID, session: Session) -> DeliveryRead:
    """Cancel a delivery that is `pending` or `retry_scheduled`."""
    try:
        delivery = await service.cancel(session, delivery_id)
    except service.NotCancellable as exc:
        raise HTTPException(409, f"Delivery is {exc.status} and cannot be cancelled.") from None
    if delivery is None:
        raise _not_found()
    return delivery
