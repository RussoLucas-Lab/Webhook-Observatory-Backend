"""Destination and route operations. Each one is a single short transaction.

DNS resolution can take seconds, so URLs are validated before the first query: no transaction or
row lock is ever held while waiting for a name server.
"""

import logging
from typing import Any
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.crypto import encrypt_secret
from app.destinations.models import Destination, EndpointDestination
from app.destinations.schemas import (
    AuthHeaderIn,
    DestinationCreate,
    DestinationRead,
    DestinationUpdate,
)
from app.endpoints.models import EndpointStatus, IngestEndpoint
from app.pagination import Cursor, Page, PageParams, build_page, paginate
from app.projects.models import Project
from app.url_safety import UrlRejected, validate_destination_url

logger = logging.getLogger(__name__)


class ProjectNotFound(Exception):
    pass


class EndpointNotFound(Exception):
    pass


class DestinationNotFound(Exception):
    pass


class EndpointRevoked(Exception):
    pass


class CrossProjectRoute(Exception):
    pass


async def _check_url(url: str, settings: Settings) -> None:
    try:
        await validate_destination_url(
            url,
            allow_private=settings.allow_private_destinations,
            allowed_ports=settings.allowed_destination_ports,
        )
    except UrlRejected as exc:
        # The reason code only: the URL may carry a token.
        logger.info("destination.url_rejected", extra={"reason": exc.reason})
        raise


def _auth_columns(header: AuthHeaderIn | None) -> dict[str, Any]:
    """The plaintext goes no further than this: it is never put on an ORM object."""
    if header is None:
        return {"auth_header_name": None, "auth_header_value_encrypted": None}
    return {
        "auth_header_name": header.name,
        "auth_header_value_encrypted": encrypt_secret(header.value.get_secret_value()),
    }


async def _require_project(session: AsyncSession, project_id: UUID) -> None:
    # Projects are never deleted, so there is no check-then-use race.
    if await session.get(Project, project_id) is None:
        raise ProjectNotFound


async def create(
    session: AsyncSession, project_id: UUID, data: DestinationCreate, settings: Settings
) -> Destination:
    await _check_url(data.url, settings)
    columns = _auth_columns(data.auth_header)
    await _require_project(session, project_id)
    destination = Destination(
        project_id=project_id,
        name=data.name,
        url=data.url,
        timeout_ms=data.timeout_ms,
        max_attempts=data.max_attempts,
        **columns,
    )
    session.add(destination)
    await session.commit()
    await session.refresh(destination)
    return destination


async def get(session: AsyncSession, destination_id: UUID) -> Destination | None:
    return await session.get(Destination, destination_id)


async def list_page(
    session: AsyncSession, project_id: UUID, params: PageParams
) -> Page[DestinationRead]:
    await _require_project(session, project_id)
    statement = paginate(
        select(Destination).where(Destination.project_id == project_id),
        Destination.created_at,
        Destination.id,
        params,
    )
    rows = (await session.scalars(statement)).all()
    return build_page(
        rows,
        params,
        to_item=DestinationRead.model_validate,
        to_cursor=lambda destination: Cursor(destination.created_at, destination.id),
    )


async def update(
    session: AsyncSession, destination_id: UUID, data: DestinationUpdate, settings: Settings
) -> Destination | None:
    if data.url is not None:
        await _check_url(data.url, settings)
    # Locked so that two concurrent updates cannot mix one's header name with the other's value.
    destination = await session.get(Destination, destination_id, with_for_update=True)
    if destination is None:
        return None

    changes = {
        field: value
        for field, value in data.model_dump(exclude_unset=True, exclude={"auth_header"}).items()
        if getattr(destination, field) != value
    }
    # A new header always counts as a change: comparing would mean decrypting the old one.
    # Removing an absent header does not.
    if "auth_header" in data.model_fields_set and (
        data.auth_header is not None or destination.has_auth_header
    ):
        changes |= _auth_columns(data.auth_header)

    for field, value in changes.items():
        setattr(destination, field, value)
    if changes:
        destination.updated_at = func.now()
    # Also commits when nothing changed: that releases the row lock now.
    await session.commit()
    if changes:
        await session.refresh(destination)
    return destination


async def _route_ends(
    session: AsyncSession, endpoint_id: UUID, destination_id: UUID
) -> tuple[IngestEndpoint, Destination]:
    """Load both ends of a route that is about to change.

    `FOR SHARE` on the endpoint conflicts with the `FOR UPDATE` of a revoke, so either this
    transaction commits first or it sees the endpoint revoked. Two links do not block each other.
    """
    endpoint = await session.get(IngestEndpoint, endpoint_id, with_for_update={"read": True})
    if endpoint is None:
        raise EndpointNotFound
    destination = await session.get(Destination, destination_id)
    if destination is None:
        raise DestinationNotFound
    if endpoint.status == EndpointStatus.REVOKED:
        raise EndpointRevoked
    return endpoint, destination


async def link(session: AsyncSession, endpoint_id: UUID, destination_id: UUID) -> None:
    endpoint, destination = await _route_ends(session, endpoint_id, destination_id)
    # No race: `project_id` never changes on either row.
    if endpoint.project_id != destination.project_id:
        raise CrossProjectRoute
    # Idempotent and safe under concurrency: a SELECT then INSERT could insert twice.
    await session.execute(
        insert(EndpointDestination)
        .values(endpoint_id=endpoint_id, destination_id=destination_id)
        .on_conflict_do_nothing(index_elements=["endpoint_id", "destination_id"])
    )
    await session.commit()


async def unlink(session: AsyncSession, endpoint_id: UUID, destination_id: UUID) -> None:
    """Idempotent. A pair of different projects was never linked, so there is nothing to check."""
    await _route_ends(session, endpoint_id, destination_id)
    await session.execute(
        delete(EndpointDestination).where(
            EndpointDestination.endpoint_id == endpoint_id,
            EndpointDestination.destination_id == destination_id,
        )
    )
    await session.commit()


async def list_linked(
    session: AsyncSession, endpoint_id: UUID, params: PageParams
) -> Page[DestinationRead]:
    """Most recently linked first, so the keyset and the cursor use the route's columns."""
    # Endpoints are never deleted, so there is no check-then-use race.
    if await session.get(IngestEndpoint, endpoint_id) is None:
        raise EndpointNotFound
    statement = paginate(
        select(Destination, EndpointDestination.created_at)
        .join(EndpointDestination, EndpointDestination.destination_id == Destination.id)
        .where(EndpointDestination.endpoint_id == endpoint_id),
        EndpointDestination.created_at,
        EndpointDestination.destination_id,
        params,
    )
    rows = (await session.execute(statement)).all()
    return build_page(
        rows,
        params,
        to_item=lambda row: DestinationRead.model_validate(row[0]),
        to_cursor=lambda row: Cursor(row[1], row[0].id),
    )
