"""The database refuses rows that break the delivery state machine's invariants."""

from typing import Any
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from tests.integration.delivery_helpers import deliveries_of, ingest, setup_route

pytestmark = pytest.mark.usefixtures("fake_dns")


async def one_delivery(
    client: AsyncClient, admin: AsyncClient, app: FastAPI
) -> tuple[dict[str, Any], dict[str, Any]]:
    endpoint, [destination] = await setup_route(admin)
    event_id = await ingest(client, endpoint)
    [delivery] = await deliveries_of(app, event_id)
    return delivery, destination


async def execute(app: FastAPI, sql: str, **params: Any) -> None:
    async with app.state.engine.begin() as connection:
        await connection.execute(text(sql), params)


@pytest.mark.parametrize(
    ("change", "constraint"),
    [
        ("status = 'processing'", "lease_iff_processing"),
        ("lease_expires_at = now()", "lease_iff_processing"),
        ("status = 'succeeded'", "completed_iff_terminal"),
        ("completed_at = now()", "completed_iff_terminal"),
        (
            "status = 'dead_letter', completed_at = now()",
            "reason_iff_dead_letter",
        ),
        ("dead_letter_reason = 'x'", "reason_iff_dead_letter"),
        ("max_attempts = 11", "max_attempts_range"),
        ("attempt_count = -1", "attempt_count_range"),
    ],
)
async def test_inconsistent_delivery_is_rejected(
    client: AsyncClient, admin_client: AsyncClient, app: FastAPI, change: str, constraint: str
) -> None:
    delivery, _ = await one_delivery(client, admin_client, app)

    with pytest.raises(IntegrityError, match=constraint):
        await execute(app, f"UPDATE deliveries SET {change} WHERE id = :id", id=delivery["id"])  # noqa: S608


async def test_attempt_rows_must_agree_with_their_outcome(
    client: AsyncClient, admin_client: AsyncClient, app: FastAPI
) -> None:
    delivery, _ = await one_delivery(client, admin_client, app)
    insert = (
        "INSERT INTO delivery_attempts (id, delivery_id, attempt_number, outcome, finished_at) "
        "VALUES (gen_random_uuid(), :id, :number, :outcome, {finished})"
    )

    with pytest.raises(IntegrityError, match="finished_iff_not_in_progress"):
        await execute(
            app, insert.format(finished="now()"), id=delivery["id"], number=1, outcome="in_progress"
        )
    with pytest.raises(IntegrityError, match="finished_iff_not_in_progress"):
        await execute(
            app, insert.format(finished="NULL"), id=delivery["id"], number=1, outcome="success"
        )


async def test_attempt_numbers_are_unique_and_positive(
    client: AsyncClient, admin_client: AsyncClient, app: FastAPI
) -> None:
    delivery, _ = await one_delivery(client, admin_client, app)
    insert = (
        "INSERT INTO delivery_attempts (id, delivery_id, attempt_number) "
        "VALUES (gen_random_uuid(), :id, :number)"
    )
    await execute(app, insert, id=delivery["id"], number=1)

    with pytest.raises(IntegrityError, match="uq_delivery_attempts_delivery_id_attempt_number"):
        await execute(app, insert, id=delivery["id"], number=1)
    with pytest.raises(IntegrityError, match="attempt_number_positive"):
        await execute(app, insert, id=delivery["id"], number=0)


async def test_second_automatic_delivery_for_a_pair_is_rejected(
    client: AsyncClient, admin_client: AsyncClient, app: FastAPI
) -> None:
    delivery, destination = await one_delivery(client, admin_client, app)
    insert = (
        "INSERT INTO deliveries (id, event_id, destination_id, max_attempts, is_replay) "
        "VALUES (gen_random_uuid(), :event_id, :destination_id, 5, :is_replay)"
    )
    params = {"event_id": delivery["event_id"], "destination_id": UUID(destination["id"])}

    with pytest.raises(IntegrityError, match="uq_deliveries_event_id_destination_id"):
        await execute(app, insert, **params, is_replay=False)
    # Replays are exempt (add-replay).
    await execute(app, insert, **params, is_replay=True)
