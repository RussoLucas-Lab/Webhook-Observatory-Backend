"""Seeding rows at chosen instants. Rows are inserted directly: statistics are about timestamps
and states that the API cannot produce on demand."""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from fastapi import FastAPI
from httpx import AsyncClient

from tests.integration.delivery_helpers import API, execute

# A fixed past day: no test depends on the time it runs at.
DAY = datetime(2026, 1, 15, tzinfo=UTC)
TERMINAL = ("succeeded", "dead_letter", "cancelled")


def at(hour: int, minute: int = 0, day: int = 15) -> datetime:
    return datetime(2026, 1, day, hour, minute, tzinfo=UTC)


def window(start: datetime, end: datetime) -> dict[str, str]:
    return {"from": start.isoformat(), "to": end.isoformat()}


async def event(app: FastAPI, endpoint_id: str, received_at: datetime) -> UUID:
    event_id = uuid4()
    await execute(
        app,
        "INSERT INTO events (id, endpoint_id, method, raw_body, body_size, headers, "
        "query_params, received_at) "
        "VALUES (:id, :endpoint_id, 'POST', '{}'::bytea, 2, '{}', '{}', :received_at)",
        id=event_id,
        endpoint_id=UUID(endpoint_id),
        received_at=received_at,
    )
    return event_id


async def delivery(
    app: FastAPI,
    event_id: UUID,
    destination_id: str,
    created_at: datetime,
    status: str = "succeeded",
) -> UUID:
    """`is_replay` so that an event can have several deliveries to one destination. The next try
    and the lease are far away, so a running worker leaves the row alone."""
    delivery_id = uuid4()
    terminal = status in TERMINAL
    await execute(
        app,
        "INSERT INTO deliveries (id, event_id, destination_id, status, max_attempts, is_replay, "
        "created_at, next_attempt_at, lease_expires_at, completed_at, dead_letter_reason) "
        "VALUES (:id, :event_id, :destination_id, "
        "CAST(CAST(:status AS text) AS delivery_status), 5, true, :created_at, "
        "now() + interval '1 day', "
        "CASE WHEN CAST(:status AS text) = 'processing' THEN now() + interval '1 day' END, "
        "CASE WHEN CAST(:terminal AS boolean) THEN now() END, "
        "CASE WHEN CAST(:status AS text) = 'dead_letter' THEN 'non_retryable_response' END)",
        id=delivery_id,
        event_id=event_id,
        destination_id=UUID(destination_id),
        status=status,
        terminal=terminal,
        created_at=created_at,
    )
    return delivery_id


async def attempt(
    app: FastAPI,
    delivery_id: UUID,
    number: int,
    started_at: datetime,
    duration_ms: int | None = None,
    outcome: str = "success",
) -> None:
    await execute(
        app,
        "INSERT INTO delivery_attempts (id, delivery_id, attempt_number, outcome, started_at, "
        "finished_at, duration_ms) VALUES (:id, :delivery_id, :number, "
        "CAST(CAST(:outcome AS text) AS attempt_outcome), :started_at, "
        "CASE WHEN CAST(:outcome AS text) <> 'in_progress' THEN now() END, :duration_ms)",
        id=uuid4(),
        delivery_id=delivery_id,
        number=number,
        outcome=outcome,
        started_at=started_at,
        duration_ms=duration_ms,
    )


async def get(admin: AsyncClient, route: str, **params: Any) -> dict[str, Any]:
    response = await admin.get(f"{API}/stats/{route}", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def counts(**statuses: int) -> dict[str, int]:
    """A `by_status` object: zero for every status not named."""
    names = ("pending", "processing", "retry_scheduled", *TERMINAL)
    return {name: 0 for name in names} | statuses
