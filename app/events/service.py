"""Event operations: storing at ingest, reading for the admin API."""

import base64
import logging
from collections.abc import Sequence
from typing import Any
from uuid import UUID

from cryptography.fernet import InvalidToken
from sqlalchemy import Row, Select, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from app.crypto import decrypt_secret
from app.deliveries import service as deliveries
from app.endpoints.models import EndpointStatus, IngestEndpoint
from app.events.models import Event
from app.events.redaction import truncate_header
from app.events.schemas import EventDetail, EventFilters, EventSummary
from app.events.signatures import is_valid_signature
from app.pagination import Cursor, Page, PageParams, build_page, paginate

logger = logging.getLogger(__name__)


class SignatureRejected(Exception):
    """The signature header is missing, repeated or wrong."""


class SignatureSecretUnreadable(Exception):
    """The stored secret cannot be decrypted, so no request can be judged."""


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


def _verify_signature(
    endpoint_id: UUID,
    secret_encrypted: bytes,
    header: str,
    raw_headers: Sequence[tuple[bytes, bytes]],
    body: bytes,
) -> None:
    """Raise unless exactly one `header` is present and it signs `body`.

    Logs name the endpoint and a reason code, never a header value or the secret.
    """
    try:
        secret = decrypt_secret(secret_encrypted)
    except InvalidToken:
        # Fail closed: accepting would silently turn verification off.
        logger.error("ingest.signature_secret_unreadable endpoint_id=%s", endpoint_id)
        raise SignatureSecretUnreadable from None
    wanted = header.lower().encode()
    values = [value for name, value in raw_headers if name.lower() == wanted]
    if not values:
        reason = "missing"
    elif len(values) > 1:
        reason = "repeated"
    elif not is_valid_signature(secret, body, values[0]):
        reason = "mismatch"
    else:
        return
    logger.info("ingest.signature_rejected endpoint_id=%s reason=%s", endpoint_id, reason)
    raise SignatureRejected


async def store_event(
    session: AsyncSession, event: Event, raw_headers: Sequence[tuple[bytes, bytes]]
) -> Event | None:
    """Second ingest transaction. `None` if the endpoint is no longer active.

    `FOR SHARE` conflicts with the `FOR UPDATE` of revoke and PATCH, so they are serialised:
    either the change is seen here, or it waits until this event is committed. So a revocation or
    a new signature secret applies to every event stored after that request returned. The foreign
    key alone would not do: it only checks that the endpoint row exists.

    Verifying inside the transaction is fine: it is CPU work only, no waiting on anyone, bounded
    by the body size limit.
    """
    endpoint = (
        await session.execute(
            select(
                IngestEndpoint.status,
                IngestEndpoint.signature_secret_encrypted,
                IngestEndpoint.signature_header,
            )
            .where(IngestEndpoint.id == event.endpoint_id)
            .with_for_update(read=True)
        )
    ).one_or_none()
    # Status first: a disabled or revoked endpoint must answer 404, signed or not.
    if endpoint is None or endpoint.status != EndpointStatus.ACTIVE:
        await session.rollback()
        return None
    if endpoint.signature_secret_encrypted is not None:
        try:
            _verify_signature(
                event.endpoint_id,
                endpoint.signature_secret_encrypted,
                endpoint.signature_header,
                raw_headers,
                event.raw_body,
            )
        except (SignatureRejected, SignatureSecretUnreadable):
            # Release the row lock now rather than when the request ends.
            await session.rollback()
            raise
        truncate_header(event.headers, endpoint.signature_header)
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
