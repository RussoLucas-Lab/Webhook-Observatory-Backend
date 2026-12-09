"""Seeding old events and reading what is left. Rows are inserted directly: age and delivery
state are what the retention tests are about, and some need a thousand events."""

from typing import Any
from uuid import UUID

from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import text

from tests.integration.delivery_helpers import fetch, setup_route

_INSERT_EVENTS = text("""
    INSERT INTO events
        (id, endpoint_id, method, raw_body, body_size, headers, query_params, received_at)
    SELECT gen_random_uuid(), :endpoint_id, 'POST', '{}'::bytea, 2, '{}', '{}',
           now() - CAST(:age AS text)::interval
    FROM generate_series(1, :count)
    RETURNING id
""")

# `is_replay` so that one event can have several deliveries to the same destination. A retry is
# an hour away, so a running worker leaves it alone.
_INSERT_DELIVERY = text("""
    INSERT INTO deliveries
        (id, event_id, destination_id, status, max_attempts, is_replay, next_attempt_at,
         lease_expires_at, completed_at, dead_letter_reason)
    SELECT gen_random_uuid(), e.id, :destination_id,
        CAST(CAST(:status AS text) AS delivery_status), 5, true,
        CASE WHEN CAST(:status AS text) = 'retry_scheduled'
             THEN now() + interval '1 hour' ELSE now() END,
        CASE WHEN CAST(:status AS text) = 'processing' THEN now() + interval '1 hour' END,
        CASE WHEN CAST(:status AS text) IN ('succeeded', 'dead_letter', 'cancelled')
             THEN now() END,
        CASE WHEN CAST(:status AS text) = 'dead_letter' THEN 'non_retryable_response' END
    FROM events e WHERE e.id = ANY(:event_ids)
    RETURNING id
""")

_INSERT_ATTEMPTS = text("""
    INSERT INTO delivery_attempts (id, delivery_id, attempt_number, outcome, finished_at)
    SELECT gen_random_uuid(), d, n,
        CAST(CAST(:outcome AS text) AS attempt_outcome),
        CASE WHEN CAST(:outcome AS text) <> 'in_progress' THEN now() END
    FROM unnest(CAST(:delivery_ids AS uuid[])) AS d, generate_series(1, :count) AS n
""")


async def route(admin: AsyncClient, **destination: Any) -> tuple[str, str]:
    """`(endpoint_id, destination_id)` of a new linked pair."""
    endpoint, [created] = await setup_route(admin, **destination)
    return endpoint["id"], created["id"]


async def seed(
    app: FastAPI,
    endpoint_id: str,
    age: str = "30 days",
    count: int = 1,
    destination_id: str | None = None,
    deliveries: tuple[str, ...] = (),
    attempts: int = 1,
) -> list[UUID]:
    """Insert `count` events of that age, each with one delivery per status in `deliveries`."""
    async with app.state.engine.begin() as connection:
        ids = list(
            await connection.scalars(
                _INSERT_EVENTS, {"endpoint_id": UUID(endpoint_id), "age": age, "count": count}
            )
        )
        for status in deliveries:
            created = list(
                await connection.scalars(
                    _INSERT_DELIVERY,
                    {"destination_id": UUID(destination_id), "status": status, "event_ids": ids},
                )
            )
            if status != "pending":
                outcome = "in_progress" if status == "processing" else "success"
                await connection.execute(
                    _INSERT_ATTEMPTS,
                    {"delivery_ids": created, "outcome": outcome, "count": attempts},
                )
    return ids


async def stored_events(app: FastAPI) -> set[UUID]:
    return {row["id"] for row in await fetch(app, "SELECT id FROM events")}
