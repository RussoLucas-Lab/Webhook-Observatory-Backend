"""A visitor's scenario becomes an ordinary event, stored like any ingested one."""

import logging
import math
import random
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.demo.scenarios import CONTENT_TYPE, SCENARIOS, DemoScenario, build_body, build_headers
from app.events import service as events
from app.events.models import Event
from app.events.redaction import filter_headers

logger = logging.getLogger(__name__)

# Demo webhooks accepted per clock hour (UTC), from everybody together. It bounds storage.
HOURLY_CAP = 60

# Counted in the database, so that a restart does not reset it. Only the current hour is read,
# through an index on `received_at`. The seed only writes completed hours.
_THIS_HOUR = text(
    """
    SELECT count(*) AS accepted,
           extract(epoch FROM date_trunc('hour', now(), 'UTC') + interval '1 hour' - now())
               AS seconds_left
    FROM events
    WHERE endpoint_id = ANY(:endpoint_ids)
      AND received_at >= date_trunc('hour', now(), 'UTC')
    """
)


class HourlyCapReached(Exception):
    def __init__(self, retry_after: int) -> None:
        super().__init__()
        self.retry_after = retry_after


class DemoUnavailable(Exception):
    """The demo data is missing, or an operator has changed it."""


async def trigger(session: AsyncSession, key: DemoScenario) -> UUID:
    # Not locked: requests at the same instant can exceed the cap by a few events.
    row = (
        await session.execute(
            _THIS_HOUR, {"endpoint_ids": [s.endpoint_id for s in SCENARIOS.values()]}
        )
    ).one()
    # Nothing was written. `store_event` starts its own transaction.
    await session.rollback()
    if row.accepted >= HOURLY_CAP:
        raise HourlyCapReached(max(1, math.ceil(row.seconds_left)))

    scenario = SCENARIOS[key]
    body = build_body(scenario, random.SystemRandom())
    raw_headers = build_headers(body)
    event = Event(
        endpoint_id=scenario.endpoint_id,
        method="POST",
        content_type=CONTENT_TYPE,
        raw_body=body,
        body_size=len(body),
        headers=filter_headers(raw_headers),
        query_params={},
        # Never the visitor's address: nothing about the visitor is stored.
        source_ip=None,
    )
    try:
        stored = await events.store_event(session, event, raw_headers)
    except (events.SignatureRejected, events.SignatureSecretUnreadable):
        raise DemoUnavailable from None
    if stored is None:
        raise DemoUnavailable
    logger.info("demo.accepted", extra={"endpoint_id": scenario.endpoint_id, "event_id": stored.id})
    return stored.id
