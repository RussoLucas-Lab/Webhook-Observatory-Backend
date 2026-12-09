"""Rendering of the API's `/metrics` body: the process-wide metrics plus two queue gauges.

The gauges are computed from the database at scrape time (ADR-0013), in the API and not the
worker: "due keeps growing" is the signal worth alerting on, and it happens when the worker is
dead.
"""

import asyncio
import logging

from prometheus_client import REGISTRY, CollectorRegistry, Gauge, generate_latest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config import Settings

logger = logging.getLogger(__name__)

# "Due" is what a worker would claim right now: keep it in step with `_CLAIM` in
# `app/worker/claim.py`. A destination that is not `active` pauses its deliveries, so it must not
# look like a stuck worker. One statement, so both counts see the same moment. A plain SELECT
# takes no row locks (MVCC), so it never waits for or blocks `FOR UPDATE SKIP LOCKED`.
_QUEUE_COUNTS = text(
    """
    SELECT
      (SELECT count(*)
         FROM deliveries d
         JOIN destinations dst ON dst.id = d.destination_id AND dst.status = 'active'
        WHERE d.status IN ('pending', 'retry_scheduled')
          AND d.next_attempt_at <= now())                            AS due,
      (SELECT count(*) FROM deliveries WHERE status = 'dead_letter') AS dead_letter
    """
)

# asyncio only keeps weak references to tasks: hold the abandoned ones until they finish.
_abandoned: set[asyncio.Task[tuple[int, int]]] = set()


async def _queue_counts(engine: AsyncEngine) -> tuple[int, int]:
    # Its own connection, released at once: no transaction stays open while the body is built.
    async with engine.connect() as connection:
        row = (await connection.execute(_QUEUE_COUNTS)).one()
    return row.due, row.dead_letter


def _forget(task: asyncio.Task[tuple[int, int]]) -> None:
    _abandoned.discard(task)
    if not task.cancelled():
        task.exception()  # Mark as retrieved so asyncio does not log it.


async def _queue_counts_within(engine: AsyncEngine, timeout_seconds: float) -> tuple[int, int]:
    task = asyncio.create_task(_queue_counts(engine))
    # Same pattern as `/health`, and for the same reason: `asyncio.timeout` waits for the
    # cancelled query to clean up, which takes seconds on a stuck connection.
    done, _ = await asyncio.wait({task}, timeout=timeout_seconds)
    if not done:
        task.cancel()
        _abandoned.add(task)
        task.add_done_callback(_forget)
        raise TimeoutError
    return task.result()


async def render(engine: AsyncEngine, settings: Settings) -> bytes:
    """The text exposition body. Never fails because the database does."""
    body = generate_latest(REGISTRY)  # counters, histograms, `process_*`, `python_*`
    try:
        due, dead_letter = await _queue_counts_within(engine, settings.health_db_timeout_seconds)
    except Exception as exc:
        # A missing series is "no data" to Prometheus. A stale value or a `0` would look healthy.
        # Type only: driver messages can contain the host and user.
        logger.warning("metrics.database_unavailable", extra={"error_type": type(exc).__name__})
        return body
    # A registry of its own: the gauges must not exist in the default one when the query fails.
    scrape = CollectorRegistry()
    Gauge(
        "webhook_deliveries_due",
        "Deliveries a worker would claim right now.",
        registry=scrape,
    ).set(due)
    Gauge(
        "webhook_deliveries_dead_letter",
        "Deliveries in the dead-letter state.",
        registry=scrape,
    ).set(dead_letter)
    # Valid: the family names of the two bodies do not overlap.
    return body + generate_latest(scrape)
