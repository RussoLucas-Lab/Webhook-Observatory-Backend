"""Ingest endpoint operations. Each one is a single short transaction."""

from uuid import UUID

from pydantic import SecretStr
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.crypto import encrypt_secret
from app.endpoints.models import EndpointStatus, IngestEndpoint
from app.endpoints.schemas import EndpointCreate, EndpointRead, EndpointUpdate, same_header
from app.endpoints.tokens import generate_token, hash_token, token_prefix
from app.pagination import Cursor, Page, PageParams, build_page, paginate
from app.projects.models import Project


class ProjectNotFound(Exception):
    pass


class EndpointRevoked(Exception):
    pass


class SameHeader(Exception):
    """`event_id_header` and `signature_header` would name the same header."""


async def _require_project(session: AsyncSession, project_id: UUID) -> None:
    # Projects are never deleted, so there is no check-then-use race.
    if await session.get(Project, project_id) is None:
        raise ProjectNotFound


async def _get_for_update(session: AsyncSession, endpoint_id: UUID) -> IngestEndpoint | None:
    """Lock the row until commit.

    "Revoked is final" spans requests: without the lock, a PATCH that read the row before a
    concurrent revoke could write `active` after it.
    """
    return await session.get(IngestEndpoint, endpoint_id, with_for_update=True)


def _encrypted(secret: SecretStr | None) -> bytes | None:
    """The column value. The plaintext is never assigned to an ORM attribute."""
    return None if secret is None else encrypt_secret(secret.get_secret_value())


async def create(
    session: AsyncSession, project_id: UUID, data: EndpointCreate
) -> tuple[IngestEndpoint, str]:
    """Return the endpoint and its plaintext token, which exists nowhere else."""
    await _require_project(session, project_id)
    token = generate_token()
    endpoint = IngestEndpoint(
        project_id=project_id,
        name=data.name,
        token_hash=hash_token(token),
        token_prefix=token_prefix(token),
        signature_secret_encrypted=_encrypted(data.signature_secret),
        signature_header=data.signature_header,
        event_id_header=data.event_id_header,
    )
    session.add(endpoint)
    await session.commit()
    await session.refresh(endpoint)
    return endpoint, token


async def get(session: AsyncSession, endpoint_id: UUID) -> IngestEndpoint | None:
    return await session.get(IngestEndpoint, endpoint_id)


async def list_page(
    session: AsyncSession, project_id: UUID, params: PageParams
) -> Page[EndpointRead]:
    await _require_project(session, project_id)
    statement = paginate(
        select(IngestEndpoint).where(IngestEndpoint.project_id == project_id),
        IngestEndpoint.created_at,
        IngestEndpoint.id,
        params,
    )
    rows = (await session.scalars(statement)).all()
    return build_page(
        rows,
        params,
        to_item=EndpointRead.model_validate,
        to_cursor=lambda endpoint: Cursor(endpoint.created_at, endpoint.id),
    )


async def update(
    session: AsyncSession, endpoint_id: UUID, data: EndpointUpdate
) -> IngestEndpoint | None:
    endpoint = await _get_for_update(session, endpoint_id)
    if endpoint is None:
        return None
    if endpoint.status == EndpointStatus.REVOKED:
        raise EndpointRevoked
    changes = {
        field: value
        for field, value in data.model_dump(
            exclude_unset=True, exclude={"signature_secret"}
        ).items()
        if getattr(endpoint, field) != value
    }
    # Judged on the values the row would have: one of the two may only exist in the database.
    # The row lock keeps a concurrent PATCH from changing the other one in between.
    if same_header(
        changes.get("event_id_header", endpoint.event_id_header),
        changes.get("signature_header", endpoint.signature_header),
    ):
        raise SameHeader
    # A new secret always counts as a change: comparing would mean decrypting the old one, and
    # equal secrets give different ciphertexts. Removing an absent secret changes nothing.
    if "signature_secret" in data.model_fields_set and (
        data.signature_secret is not None or endpoint.has_signature_secret
    ):
        changes["signature_secret_encrypted"] = _encrypted(data.signature_secret)
    for field, value in changes.items():
        setattr(endpoint, field, value)
    if changes:
        endpoint.updated_at = func.now()
    # Also commits when nothing changed: that releases the row lock now.
    await session.commit()
    if changes:
        await session.refresh(endpoint)
    return endpoint


async def revoke(session: AsyncSession, endpoint_id: UUID) -> IngestEndpoint | None:
    """Idempotent: revoking a revoked endpoint writes nothing."""
    endpoint = await _get_for_update(session, endpoint_id)
    if endpoint is None:
        return None
    changed = endpoint.status != EndpointStatus.REVOKED
    if changed:
        endpoint.status = EndpointStatus.REVOKED
        # `now()` is the transaction start time, so both are equal.
        endpoint.revoked_at = func.now()
        endpoint.updated_at = func.now()
    await session.commit()
    if changed:
        await session.refresh(endpoint)
    return endpoint
