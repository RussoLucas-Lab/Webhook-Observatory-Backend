"""Ingest endpoint routes. Mounted under `/api/v1` by `app.api`, which adds authentication.

Creating and listing need a project, so they nest under it. Ids are globally unique, so item
routes are flat.
"""

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.endpoints import service
from app.endpoints.models import IngestEndpoint
from app.endpoints.schemas import (
    SAME_HEADER_MESSAGE,
    EndpointCreate,
    EndpointCreated,
    EndpointRead,
    EndpointUpdate,
)
from app.openapi import conflict, not_found
from app.pagination import Page, PageQuery

project_endpoints_router = APIRouter(prefix="/projects/{project_id}/endpoints", tags=["endpoints"])
endpoints_router = APIRouter(prefix="/endpoints", tags=["endpoints"])

Session = Annotated[AsyncSession, Depends(get_session)]


def _found(endpoint: IngestEndpoint | None) -> IngestEndpoint:
    if endpoint is None:
        raise HTTPException(404, "Endpoint not found.")
    return endpoint


def _project_not_found() -> HTTPException:
    return HTTPException(404, "Project not found.")


@project_endpoints_router.post(
    "", status_code=201, response_model=EndpointCreated, responses=not_found("Project")
)
async def create_endpoint(
    project_id: UUID,
    data: EndpointCreate,
    session: Session,
    request: Request,
    response: Response,
) -> EndpointCreated:
    try:
        endpoint, token = await service.create(session, project_id, data)
    except service.ProjectNotFound:
        raise _project_not_found() from None
    # The body holds the token: no browser or proxy may keep a copy.
    response.headers["Cache-Control"] = "no-store"
    # From settings, not from the request: the `Host` header is client-controlled.
    base_url = request.app.state.settings.public_base_url
    return EndpointCreated(
        **EndpointRead.model_validate(endpoint).model_dump(),
        token=token,
        ingest_url=f"{base_url}/ingest/{token}",
    )


@project_endpoints_router.get("", response_model=Page[EndpointRead], responses=not_found("Project"))
async def list_endpoints(
    project_id: UUID, params: PageQuery, session: Session
) -> Page[EndpointRead]:
    try:
        return await service.list_page(session, project_id, params)
    except service.ProjectNotFound:
        raise _project_not_found() from None


@endpoints_router.get(
    "/{endpoint_id}", response_model=EndpointRead, responses=not_found("Endpoint")
)
async def get_endpoint(endpoint_id: UUID, session: Session) -> Any:
    return _found(await service.get(session, endpoint_id))


@endpoints_router.patch(
    "/{endpoint_id}",
    response_model=EndpointRead,
    responses=not_found("Endpoint") | conflict("Endpoint is revoked and cannot be changed."),
)
async def update_endpoint(endpoint_id: UUID, data: EndpointUpdate, session: Session) -> Any:
    try:
        return _found(await service.update(session, endpoint_id, data))
    except service.EndpointRevoked:
        raise HTTPException(409, "Endpoint is revoked and cannot be changed.") from None
    except service.SameHeader:
        # The shape of any other validation error, pointing at what the client sent.
        sent = "event_id_header" in data.model_fields_set
        field = "event_id_header" if sent else "signature_header"
        error = {"type": "value_error", "loc": ("body", field), "msg": SAME_HEADER_MESSAGE}
        raise RequestValidationError([error]) from None


@endpoints_router.post(
    "/{endpoint_id}/revoke", response_model=EndpointRead, responses=not_found("Endpoint")
)
async def revoke_endpoint(endpoint_id: UUID, session: Session) -> Any:
    return _found(await service.revoke(session, endpoint_id))
