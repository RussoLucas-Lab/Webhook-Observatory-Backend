"""Event operations: storing at ingest, reading for the admin API."""

import base64
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from cryptography.fernet import InvalidToken
from sqlalchemy import Row, Select, case, func, select, text, true
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute
from sqlalchemy.sql.selectable import Lateral

from app.crypto import decrypt_secret
from app.deliveries import service as deliveries
from app.deliveries.models import Delivery, DeliveryStatus
from app.deliveries.schemas import DeliveryStatusCounts
from app.endpoints.models import EndpointStatus, IngestEndpoint
from app.events import dedup
from app.events.models import Event
from app.events.redaction import truncate_header
from app.events.schemas import (
    DeliverySummary,
    EventDetail,
    EventFilters,
    EventSummary,
    OverallDeliveryStatus,
)
from app.events.signatures import is_valid_signature
from app.pagination import Cursor, Page, PageParams, build_page, paginate

logger = logging.getLogger(__name__)


class SignatureRejected(Exception):
    """The signature header is missing, repeated or wrong."""


class SignatureSecretUnreadable(Exception):
    """The stored secret cannot be decrypted, so no request can be judged."""


@dataclass(frozen=True)
class StoredEvent:
    """The event behind an accepted request."""

    id: UUID
    received_at: datetime
    # True: this is the event stored earlier under the same id, and nothing was written now.
    duplicate: bool = False


# Only these are read for a list: never the (possibly large) body, headers or query.
_SUMMARY_COLUMNS = (
    Event.id,
    Event.endpoint_id,
    IngestEndpoint.project_id,
    Event.external_event_id,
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
        logger.error("ingest.signature_secret_unreadable", extra={"endpoint_id": endpoint_id})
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
    logger.info("ingest.signature_rejected", extra={"endpoint_id": endpoint_id, "reason": reason})
    raise SignatureRejected


def _read_event_id(
    endpoint_id: UUID, header: str, raw_headers: Sequence[tuple[bytes, bytes]]
) -> str | None:
    """The id to deduplicate on. The log gets a reason code, never the sender's value."""
    reason = dedup.unusable_reason(header, raw_headers)
    if reason is not None:
        logger.info(
            "ingest.event_id_unusable", extra={"endpoint_id": endpoint_id, "reason": reason}
        )
    return dedup.external_event_id(header, raw_headers)


async def _insert_unless_known(session: AsyncSession, event: Event) -> StoredEvent | None:
    """Insert the event. `None`: the endpoint already has an event with this id.

    The unique index is the arbiter. Looking first and then inserting would be a race: two
    simultaneous requests would both see nothing. Here the second INSERT waits for the first
    transaction: if that commits, this one inserts nothing; if it rolls back, this one inserts.
    The conflict target is spelled out so that no other violation passes for a duplicate.
    An event without an id is outside the partial index and can never conflict.
    """
    statement = (
        insert(Event)
        .values(
            endpoint_id=event.endpoint_id,
            external_event_id=event.external_event_id,
            method=event.method,
            content_type=event.content_type,
            raw_body=event.raw_body,
            body_size=event.body_size,
            headers=event.headers,
            query_params=event.query_params,
            source_ip=event.source_ip,
        )
        .on_conflict_do_nothing(
            index_elements=[Event.external_event_id, Event.endpoint_id],
            index_where=Event.external_event_id.is_not(None),
        )
        # `received_at` is set by the database.
        .returning(Event.id, Event.received_at)
    )
    row = (await session.execute(statement)).one_or_none()
    return None if row is None else StoredEvent(row.id, row.received_at)


async def _find_duplicate(session: AsyncSession, event: Event) -> StoredEvent | None:
    # A new statement, so under READ COMMITTED (the PostgreSQL default, which we rely on) it sees
    # the row that the transaction we waited for has just committed.
    statement = select(Event.id, Event.received_at).where(
        Event.endpoint_id == event.endpoint_id,
        Event.external_event_id == event.external_event_id,
    )
    row = (await session.execute(statement)).one_or_none()
    return None if row is None else StoredEvent(row.id, row.received_at, duplicate=True)


async def store_event(
    session: AsyncSession, event: Event, raw_headers: Sequence[tuple[bytes, bytes]]
) -> StoredEvent | None:
    """Second ingest transaction. `None` if the endpoint is no longer active.

    `FOR SHARE` conflicts with the `FOR UPDATE` of revoke and PATCH, so they are serialised:
    either the change is seen here, or it waits until this event is committed. So a revocation,
    a new signature secret or a new event id header applies to every event stored after that
    request returned. The foreign key alone would not do: it only checks that the endpoint row
    exists.

    Duplicates are judged last, after status and signature: only a sender that may post to the
    endpoint learns whether an id is known.

    Verifying inside the transaction is fine: it is CPU work only, no waiting on anyone, bounded
    by the body size limit.
    """
    endpoint = (
        await session.execute(
            select(
                IngestEndpoint.status,
                IngestEndpoint.signature_secret_encrypted,
                IngestEndpoint.signature_header,
                IngestEndpoint.event_id_header,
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
    if endpoint.event_id_header is not None:
        event.external_event_id = _read_event_id(
            event.endpoint_id, endpoint.event_id_header, raw_headers
        )

    # Twice at most. The conflicting event can only be missing from the SELECT if it was deleted
    # in between, which retention does (`app/worker/retention.py`).
    for _ in range(2):
        stored = await _insert_unless_known(session, event)
        if stored is not None:
            # Same transaction: the event and its deliveries are committed together.
            await session.execute(
                _CREATE_DELIVERIES, {"event_id": stored.id, "endpoint_id": event.endpoint_id}
            )
            await session.commit()
            return stored
        duplicate = await _find_duplicate(session, event)
        if duplicate is not None:
            # Nothing was written: this just releases the row lock.
            await session.rollback()
            logger.info(
                "ingest.duplicate",
                extra={"endpoint_id": event.endpoint_id, "event_id": duplicate.id},
            )
            return duplicate
    raise RuntimeError("an event conflicted with a stored one that cannot be found")


def _delivery_summary_subquery() -> Lateral:
    """Per event: a count for each delivery status, `total` and `overall_status`.

    LATERAL, so it runs once for each event the outer query produces (an index lookup on
    `deliveries.event_id`) instead of aggregating the whole table first. An aggregate without
    GROUP BY always returns one row, so the join drops no event.

    `overall_status` is defined only here: the response and the `delivery_status` filter both read
    this column, so they cannot disagree.
    """
    counts = (
        select(
            func.count().label("total"),
            *(
                func.count().filter(Delivery.status == status).label(status.value)
                for status in DeliveryStatus
            ),
        )
        .where(Delivery.event_id == Event.id)
        # `events` belongs to the outer query: it must not be scanned again in here.
        .correlate(Event)
        .subquery("counts")
    )
    c = counts.c
    active = c.pending + c.processing + c.retry_scheduled
    # First match wins: only a dead letter needs a person, so it beats work still running.
    overall_status = case(
        (c.total == 0, OverallDeliveryStatus.NO_DELIVERIES.value),
        (c.dead_letter > 0, OverallDeliveryStatus.FAILED.value),
        (active > 0, OverallDeliveryStatus.IN_PROGRESS.value),
        (c.succeeded > 0, OverallDeliveryStatus.SUCCEEDED.value),
        else_=OverallDeliveryStatus.CANCELLED.value,
    )
    return select(counts, overall_status.label("overall_status")).lateral("delivery_summary")


def _select_events(*extra: InstrumentedAttribute[Any]) -> tuple[Select[Any], Lateral]:
    """Events with their summary, in one statement. The subquery is returned to filter on."""
    summary = _delivery_summary_subquery()
    statement = (
        select(*_SUMMARY_COLUMNS, *extra, *summary.c)
        # `project_id` is not copied into `events`: it is read from the endpoint.
        .join(IngestEndpoint, IngestEndpoint.id == Event.endpoint_id)
        .join(summary, true())
    )
    return statement, summary


def _to_summary(row: Row[Any]) -> EventSummary:
    delivery_summary = DeliverySummary(
        total=row.total,
        by_status=DeliveryStatusCounts.model_validate(row._mapping),
        overall_status=row.overall_status,
    )
    return EventSummary.model_validate({**row._mapping, "delivery_summary": delivery_summary})


async def list_page(
    session: AsyncSession, filters: EventFilters, params: PageParams
) -> Page[EventSummary]:
    statement, summary = _select_events()
    if filters.endpoint_id is not None:
        statement = statement.where(Event.endpoint_id == filters.endpoint_id)
    if filters.project_id is not None:
        statement = statement.where(IngestEndpoint.project_id == filters.project_id)
    if filters.external_event_id is not None:
        statement = statement.where(Event.external_event_id == filters.external_event_id)
    if filters.from_ is not None:
        statement = statement.where(Event.received_at >= filters.from_)
    if filters.to is not None:
        statement = statement.where(Event.received_at < filters.to)
    if filters.delivery_status is not None:
        # On a derived value, so no index helps: events are read newest first until the page
        # is full. A rare status on a large table scans many of them.
        statement = statement.where(summary.c.overall_status == filters.delivery_status.value)

    rows = (await session.execute(paginate(statement, Event.received_at, Event.id, params))).all()
    return build_page(
        rows,
        params,
        to_item=_to_summary,
        to_cursor=lambda row: Cursor(row.received_at, row.id),
    )


async def get_detail(session: AsyncSession, event_id: UUID) -> EventDetail | None:
    statement, _ = _select_events(Event.headers, Event.query_params, Event.raw_body)
    row = (await session.execute(statement.where(Event.id == event_id))).one_or_none()
    if row is None:
        return None

    body: str | None = None
    body_base64: str | None = None
    try:
        body = row.raw_body.decode("utf-8")
    except UnicodeDecodeError:
        body_base64 = base64.b64encode(row.raw_body).decode("ascii")
    return EventDetail(
        **_to_summary(row).model_dump(),
        headers=row.headers,
        query_params=row.query_params,
        body=body,
        body_base64=body_base64,
        deliveries=await deliveries.list_for_event(session, event_id),
    )


async def get_body(session: AsyncSession, event_id: UUID) -> Row[tuple[bytes, str | None]] | None:
    statement = select(Event.raw_body, Event.content_type).where(Event.id == event_id)
    return (await session.execute(statement)).one_or_none()
