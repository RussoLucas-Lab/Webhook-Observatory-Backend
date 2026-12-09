"""Deletes expired events, beside the dispatch loop. See ADR-0014.

An event is expired when it is older than `RETENTION_DAYS` by the database's clock. It is kept
while any of its deliveries still has work to do. Deliveries and attempts go with their event
(`ON DELETE CASCADE`).

Log records carry counts and the exception class only: never an id, header, body or URL.
"""

import asyncio
import logging
import time
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.deliveries.models import DeliveryStatus
from app.metrics.definitions import EVENTS_DELETED
from app.worker.timing import wait_for_stop

logger = logging.getLogger("app.worker.retention")

# A unit test compares it with `DeliveryStatus`, so a new status cannot pass as finished.
NON_TERMINAL_STATUSES = (
    DeliveryStatus.PENDING,
    DeliveryStatus.PROCESSING,
    DeliveryStatus.RETRY_SCHEDULED,
)
_UNFINISHED = ", ".join(f"'{status.value}'" for status in NON_TERMINAL_STATUSES)
# Only our own enum values are interpolated.
_NO_UNFINISHED_DELIVERY = f"""NOT EXISTS (
          SELECT 1 FROM deliveries d
          WHERE d.event_id = e.id AND d.status IN ({_UNFINISHED})
      )"""  # noqa: S608

# Two statements in one transaction: lock, then check again. Under READ COMMITTED a statement
# sees the data as of its start, so a replay committed while the first one runs can be invisible
# to it. Once the rows are locked no new delivery can reference them (the foreign key check needs
# a lock that conflicts with FOR UPDATE), and the second statement, with a newer snapshot, has
# the final word. SKIP LOCKED leaves rows held by a replay or by another worker's sweep.
LOCK_CANDIDATES = text(f"""
    SELECT e.id
    FROM events e
    WHERE e.received_at < now() - make_interval(days => :retention_days)
      AND {_NO_UNFINISHED_DELIVERY}
    ORDER BY e.received_at, e.id
    LIMIT :batch_size
    FOR UPDATE OF e SKIP LOCKED
""")  # noqa: S608  (only our own constants are interpolated)

DELETE_LOCKED = text(f"""
    DELETE FROM events e
    WHERE e.id = ANY(:ids)
      AND {_NO_UNFINISHED_DELIVERY}
    RETURNING e.id
""")  # noqa: S608


async def delete_batch(
    session: AsyncSession, retention_days: int, batch_size: int
) -> tuple[int, int]:
    """Delete up to `batch_size` expired events and commit. Returns `(locked, deleted)`."""
    ids: list[UUID] = list(
        await session.scalars(
            LOCK_CANDIDATES, {"retention_days": retention_days, "batch_size": batch_size}
        )
    )
    deleted = 0
    if ids:
        deleted = len((await session.scalars(DELETE_LOCKED, {"ids": ids})).all())
    await session.commit()
    return len(ids), deleted


async def sweep(
    sessionmaker: async_sessionmaker[AsyncSession], settings: Settings, stop: asyncio.Event
) -> int:
    """Delete batch after batch until none is left or a stop is requested. Never raises."""
    started = time.perf_counter()
    deleted = 0
    try:
        while not stop.is_set():
            async with sessionmaker() as session:
                locked, removed = await delete_batch(
                    session, settings.retention_days, settings.retention_batch_size
                )
            deleted += removed
            EVENTS_DELETED.inc(removed)
            # Locked, not deleted: a batch whose second check rejects rows must not end it.
            if locked < settings.retention_batch_size:
                break
    except Exception as exc:
        # Deliberately broad: a failed sweep must not take the worker down. The class name
        # only, because the text could hold a DSN. Committed batches stay deleted.
        logger.warning(
            "retention.failed",
            extra={"error_type": type(exc).__name__, "deleted_count": deleted},
        )
        return deleted
    logger.info(
        "retention.completed",
        extra={
            "deleted_count": deleted,
            "duration_ms": round((time.perf_counter() - started) * 1000),
        },
    )
    return deleted


async def run_retention(
    sessionmaker: async_sessionmaker[AsyncSession], settings: Settings, stop: asyncio.Event
) -> None:
    """Sweep at once, then again one interval after each sweep ends."""
    while not stop.is_set():
        await sweep(sessionmaker, settings, stop)
        await wait_for_stop(stop, settings.retention_interval_seconds)
