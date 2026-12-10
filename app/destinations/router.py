"""Destination and route endpoints. Mounted under `/api/v1` by `app.api`, which adds auth.

The admin dependency runs before the handler, so an unauthenticated request never causes a DNS
lookup.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.destinations import service
from app.destinations.models import Destination
from app.destinations.schemas import DestinationCreate, DestinationRead, DestinationUpdate
from app.errors import RouteValidationError
from app.openapi import conflict, not_found
from app.pagination import Page, PageQuery
from app.url_safety import UrlRejected

project_destinations_router = APIRouter(
    prefix="/projects/{project_id}/destinations", tags=["destinations"]
)
destinations_router = APIRouter(prefix="/destinations", tags=["destinations"])
endpoint_destinations_router = APIRouter(
    prefix="/endpoints/{endpoint_id}/destinations", tags=["destination routes"]
)

Session = Annotated[AsyncSession, Depends(get_session)]

_ROUTE_ERRORS = not_found("Endpoint", "Destination") | conflict(
    "Endpoint is revoked and its routes cannot be changed."
)


@contextmanager
def _problems() -> Iterator[None]:
    """Turn the service's errors into HTTP errors, the same way for every route."""
    try:
        yield
    except UrlRejected as exc:
        # The shape of any other validation error. The URL is not echoed.
        error = {"type": "value_error", "loc": ("body", "url"), "msg": exc.message}
        raise RequestValidationError([error]) from None
    except service.ProjectNotFound:
        raise HTTPException(404, "Project not found.") from None
    except service.EndpointNotFound:
        raise HTTPException(404, "Endpoint not found.") from None
    except service.DestinationNotFound:
        raise HTTPException(404, "Destination not found.") from None
    except service.EndpointRevoked:
        raise HTTPException(409, "Endpoint is revoked and its routes cannot be changed.") from None
    except service.CrossProjectRoute:
        # The shape of any other validation error: `errors` is always present on a 422.
        error = {
            "type": "value_error",
            "loc": ("path", "destination_id"),
            "msg": "Endpoint and destination belong to different projects.",
        }
        raise RouteValidationError([error], error["msg"]) from None


def _found(destination: Destination | None) -> Destination:
    if destination is None:
        raise HTTPException(404, "Destination not found.")
    return destination


@project_destinations_router.post(
    "", status_code=201, response_model=DestinationRead, responses=not_found("Project")
)
async def create_destination(
    project_id: UUID, data: DestinationCreate, session: Session, request: Request
) -> Any:
    with _problems():
        return await service.create(session, project_id, data, request.app.state.settings)


@project_destinations_router.get(
    "", response_model=Page[DestinationRead], responses=not_found("Project")
)
async def list_destinations(
    project_id: UUID, params: PageQuery, session: Session
) -> Page[DestinationRead]:
    with _problems():
        return await service.list_page(session, project_id, params)


@destinations_router.get(
    "/{destination_id}", response_model=DestinationRead, responses=not_found("Destination")
)
async def get_destination(destination_id: UUID, session: Session) -> Any:
    return _found(await service.get(session, destination_id))


@destinations_router.patch(
    "/{destination_id}", response_model=DestinationRead, responses=not_found("Destination")
)
async def update_destination(
    destination_id: UUID, data: DestinationUpdate, session: Session, request: Request
) -> Any:
    with _problems():
        settings = request.app.state.settings
        return _found(await service.update(session, destination_id, data, settings))


@endpoint_destinations_router.get(
    "", response_model=Page[DestinationRead], responses=not_found("Endpoint")
)
async def list_endpoint_destinations(
    endpoint_id: UUID, params: PageQuery, session: Session
) -> Page[DestinationRead]:
    with _problems():
        return await service.list_linked(session, endpoint_id, params)


@endpoint_destinations_router.put(
    "/{destination_id}",
    status_code=204,
    response_class=Response,
    responses=_ROUTE_ERRORS,
)
async def link_destination(endpoint_id: UUID, destination_id: UUID, session: Session) -> None:
    with _problems():
        await service.link(session, endpoint_id, destination_id)


@endpoint_destinations_router.delete(
    "/{destination_id}",
    status_code=204,
    response_class=Response,
    responses=_ROUTE_ERRORS,
)
async def unlink_destination(endpoint_id: UUID, destination_id: UUID, session: Session) -> None:
    with _problems():
        await service.unlink(session, endpoint_id, destination_id)
