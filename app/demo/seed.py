"""Demo data: `python -m app.demo.seed`. Safe to run on every start.

Every row has a deterministic id and is written with `ON CONFLICT DO NOTHING`, so there is no
"already seeded" flag to keep in step with the data: running again adds only what is missing.
The history is made of finished deliveries, which the worker never claims.
"""

import asyncio
import logging
import random
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import ConfigError, Settings, get_settings
from app.db import create_engine
from app.deliveries.models import AttemptOutcome, Delivery, DeliveryAttempt, DeliveryStatus
from app.demo.scenarios import (
    CONTENT_TYPE,
    PROJECT_DESCRIPTION,
    PROJECT_ID,
    PROJECT_NAME,
    SCENARIOS,
    DemoScenario,
    Scenario,
    build_body,
    build_headers,
    demo_id,
)
from app.destinations.models import Destination, EndpointDestination
from app.endpoints.models import IngestEndpoint
from app.endpoints.tokens import generate_token, hash_token, token_prefix
from app.events.models import Event
from app.events.redaction import filter_headers
from app.logging_config import configure_logging
from app.projects.models import Project
from app.worker.results import result_from_status
from app.worker.retry import REASON_MAX_ATTEMPTS_EXHAUSTED

logger = logging.getLogger("app.demo.seed")

HISTORY_DAYS = 7
# Shares of the history, so that most of it is healthy.
_WEIGHTS = {DemoScenario.SUCCESS: 80, DemoScenario.RECOVERS: 14, DemoScenario.DEAD_LETTER: 6}


def receiver_url(settings: Settings, scenario: Scenario) -> str:
    return f"{settings.public_base_url}/demo/receivers/{scenario.key}"


def history_hours(settings: Settings, now: datetime) -> list[datetime]:
    """Start of each completed hour that retention would keep whole, oldest first."""
    days = HISTORY_DAYS
    if settings.retention_days:
        days = min(days, settings.retention_days)
    current = now.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    # The oldest hour of the window is left out: part of it has already expired, and every run
    # would put back what the worker had just deleted.
    return [current - timedelta(hours=back) for back in range(days * 24 - 1, 0, -1)]


@dataclass
class _Rows:
    events: list[dict[str, Any]] = field(default_factory=list)
    deliveries: list[dict[str, Any]] = field(default_factory=list)
    attempts: list[dict[str, Any]] = field(default_factory=list)


def _add_event(
    rows: _Rows, event_id: UUID, scenario: Scenario, received_at: datetime, rng: random.Random
) -> None:
    body = build_body(scenario, rng)
    rows.events.append(
        {
            "id": event_id,
            "endpoint_id": scenario.endpoint_id,
            "method": "POST",
            "content_type": CONTENT_TYPE,
            "raw_body": body,
            "body_size": len(body),
            "headers": filter_headers(build_headers(body)),
            "query_params": {},
            "source_ip": None,
            "received_at": received_at,
        }
    )


def _add_delivery(
    rows: _Rows,
    delivery_id: UUID,
    event_id: UUID,
    scenario: Scenario,
    created_at: datetime,
    statuses: tuple[int, ...],
    *,
    is_replay: bool = False,
) -> None:
    """A finished delivery with one attempt per status, spaced like the real retries."""
    started_at = created_at + timedelta(seconds=1)
    finished_at = started_at
    for number, status in enumerate(statuses, start=1):
        if number > 1:
            # 5 s, then 10 s: the default backoff.
            started_at = finished_at + timedelta(seconds=5 * 2 ** (number - 2))
        duration_ms = 20 + (delivery_id.int >> number) % 180
        finished_at = started_at + timedelta(milliseconds=duration_ms)
        result = result_from_status(status, "", duration_ms)
        rows.attempts.append(
            {
                "id": demo_id(f"attempt:{delivery_id}:{number}"),
                "delivery_id": delivery_id,
                "attempt_number": number,
                "outcome": result.outcome,
                "http_status": status,
                "error_code": result.error_code,
                "error_message": result.error_message,
                "response_excerpt": "",
                "started_at": started_at,
                "finished_at": finished_at,
                "duration_ms": duration_ms,
            }
        )
    succeeded = result.outcome == AttemptOutcome.SUCCESS
    rows.deliveries.append(
        {
            "id": delivery_id,
            "event_id": event_id,
            "destination_id": scenario.destination_id,
            "status": DeliveryStatus.SUCCEEDED if succeeded else DeliveryStatus.DEAD_LETTER,
            "attempt_count": len(statuses),
            "max_attempts": scenario.max_attempts,
            "next_attempt_at": started_at,
            "last_error_code": result.error_code,
            "dead_letter_reason": None if succeeded else REASON_MAX_ATTEMPTS_EXHAUSTED,
            "is_replay": is_replay,
            "created_at": created_at,
            "updated_at": finished_at,
            "completed_at": finished_at,
        }
    )


def _history(hours: list[datetime]) -> _Rows:
    rows = _Rows()
    for hour in hours:
        # Seeded with the hour: the same hour always gives the same rows.
        rng = random.Random(int(hour.timestamp()))  # noqa: S311  (fake data, not a secret)
        for index in range(rng.randint(1, 4)):
            key = rng.choices(list(_WEIGHTS), weights=list(_WEIGHTS.values()))[0]
            scenario = SCENARIOS[key]
            # Stops short of the hour's end, so the retries are over before `now`.
            received_at = hour + timedelta(seconds=rng.uniform(0, 3500))
            event_id = demo_id(f"event:{hour.isoformat()}:{index}")
            _add_event(rows, event_id, scenario, received_at, rng)
            _add_delivery(
                rows,
                demo_id(f"delivery:{event_id}"),
                event_id,
                scenario,
                received_at,
                scenario.statuses,
            )
    return rows


def _add_replayed_event(rows: _Rows, hours: list[datetime]) -> None:
    """One dead letter that someone replayed successfully once the destination was back.

    A fixed id: there is only one. It is written again after retention has deleted it.
    """
    scenario = SCENARIOS[DemoScenario.DEAD_LETTER]
    event_id = demo_id("replayed-event")
    # Two thirds into the window: recent enough to be found, old enough to stay a while.
    received_at = hours[len(hours) * 2 // 3] + timedelta(minutes=10)
    rng = random.Random("replayed-event")  # noqa: S311
    _add_event(rows, event_id, scenario, received_at, rng)
    _add_delivery(
        rows, demo_id("replayed:original"), event_id, scenario, received_at, scenario.statuses
    )
    _add_delivery(
        rows,
        demo_id("replayed:replay"),
        event_id,
        scenario,
        received_at + timedelta(minutes=20),
        (200,),
        is_replay=True,
    )


async def _seed_resources(session: AsyncSession, settings: Settings, created_at: datetime) -> None:
    stamps = {"created_at": created_at, "updated_at": created_at}
    await session.execute(
        insert(Project)
        .values(id=PROJECT_ID, name=PROJECT_NAME, description=PROJECT_DESCRIPTION, **stamps)
        .on_conflict_do_nothing()
    )
    for scenario in SCENARIOS.values():
        # Hashed and discarded: nobody knows it, so `/ingest` is closed for this endpoint.
        token = generate_token()
        await session.execute(
            insert(IngestEndpoint)
            .values(
                id=scenario.endpoint_id,
                project_id=PROJECT_ID,
                name=scenario.endpoint_name,
                token_hash=hash_token(token),
                token_prefix=token_prefix(token),
                **stamps,
            )
            .on_conflict_do_nothing()
        )
        statement = insert(Destination).values(
            id=scenario.destination_id,
            project_id=PROJECT_ID,
            name=scenario.destination_name,
            url=receiver_url(settings, scenario),
            max_attempts=scenario.max_attempts,
            **stamps,
        )
        # The one thing a later run changes: a new `PUBLIC_BASE_URL` must take effect.
        await session.execute(
            statement.on_conflict_do_update(
                index_elements=[Destination.id],
                set_={"url": statement.excluded.url, "updated_at": func.now()},
                where=Destination.url != statement.excluded.url,
            )
        )
        await session.execute(
            insert(EndpointDestination)
            .values(
                endpoint_id=scenario.endpoint_id,
                destination_id=scenario.destination_id,
                created_at=created_at,
            )
            .on_conflict_do_nothing()
        )


async def seed(session: AsyncSession, settings: Settings, now: datetime | None = None) -> None:
    """Everything in one transaction: a seed that fails leaves nothing half-done."""
    hours = history_hours(settings, now or datetime.now(UTC))
    rows = _history(hours)
    _add_replayed_event(rows, hours)
    async with session.begin():
        await _seed_resources(session, settings, hours[0])
        # Parents before children. A list of parameters is sent in batches.
        for model, values in (
            (Event, rows.events),
            (Delivery, rows.deliveries),
            (DeliveryAttempt, rows.attempts),
        ):
            await session.execute(insert(model).on_conflict_do_nothing(), values)


async def _run(settings: Settings) -> None:
    engine = create_engine(settings)
    try:
        async with async_sessionmaker(engine)() as session:
            await seed(session, settings)
    finally:
        await engine.dispose()


def main() -> int:
    try:
        settings = get_settings()
    except ConfigError as exc:
        print(exc, file=sys.stderr)
        return 1
    # It writes fake data: never into an instance that did not ask to be a demo.
    if not settings.demo_mode:
        print("The demo seed needs DEMO_MODE=true. Nothing was written.", file=sys.stderr)
        return 1
    configure_logging(settings, "seed")
    try:
        asyncio.run(_run(settings))
    except Exception as exc:
        # The class name only: a database error's text can hold connection details.
        logger.error("demo.seed_failed", extra={"error_type": type(exc).__name__})
        return 1
    logger.info("demo.seeded")
    return 0


if __name__ == "__main__":
    sys.exit(main())
