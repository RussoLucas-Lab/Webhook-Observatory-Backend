"""Claiming and finishing deliveries (ADR-0008), without sending anything."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import text

from app.deliveries.models import AttemptOutcome
from app.worker.claim import Job, claim_batch, claim_in_transaction, finish
from app.worker.results import AttemptResult, result_from_status
from tests.integration.delivery_helpers import (
    API,
    attempts_of,
    fetch,
    finish_delivery,
    ingest,
    setup_route,
)

pytestmark = pytest.mark.usefixtures("fake_dns")

LEASE = 60


async def claim(app: FastAPI, batch_size: int = 10) -> list[Job]:
    async with app.state.sessionmaker() as session:
        return await claim_batch(session, batch_size, LEASE)


async def delivery(app: FastAPI, delivery_id: UUID) -> dict[str, Any]:
    [row] = await fetch(app, "SELECT * FROM deliveries WHERE id = :id", id=delivery_id)
    return row


async def pending(app: FastAPI, count: int, admin: AsyncClient, client: AsyncClient) -> list[UUID]:
    """`count` due deliveries to one active destination (one event each), oldest first."""
    endpoint, _ = await setup_route(admin)
    for _ in range(count):
        await ingest(client, endpoint)
    rows = await fetch(app, "SELECT id FROM deliveries ORDER BY created_at, id")
    return [row["id"] for row in rows]


async def test_claimed_state_before_sending(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    [delivery_id] = await pending(app, 1, admin_client, client)

    [job] = await claim(app)

    row = await delivery(app, delivery_id)
    assert job.delivery_id == delivery_id
    assert job.attempt_number == 1
    assert row["status"] == "processing"
    assert row["attempt_count"] == 1
    lease_in = (row["lease_expires_at"] - datetime.now(UTC)).total_seconds()
    assert LEASE - 5 < lease_in <= LEASE
    [attempt] = await attempts_of(app, delivery_id)
    assert attempt["attempt_number"] == 1
    assert attempt["outcome"] == "in_progress"
    assert attempt["started_at"] is not None
    assert attempt["finished_at"] is None


async def test_job_carries_what_is_needed_to_send(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint, [destination] = await setup_route(admin_client, timeout_ms=2500)
    event_id = await ingest(client, endpoint, b"payload", **{"Content-Type": "text/plain"})

    [job] = await claim(app)

    assert str(job.event_id) == event_id
    assert job.body == b"payload"
    assert job.content_type == "text/plain"
    assert job.url == destination["url"]
    assert job.timeout_ms == 2500
    assert job.auth_header_name is None


async def test_a_held_claim_is_skipped_not_waited_for(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    ids = await pending(app, 3, admin_client, client)
    async with app.state.sessionmaker() as holder:
        held = await claim_in_transaction(holder, 2, LEASE)  # uncommitted: the locks stay

        # `wait_for` would fail the test if B waited for A's locks.
        others = await asyncio.wait_for(claim(app, 10), timeout=3)

        assert len(held) == 2
        assert len(others) == 1
        assert {job.delivery_id for job in held} | {others[0].delivery_id} == set(ids)
        assert not {job.delivery_id for job in held} & {others[0].delivery_id}
        await holder.rollback()


async def test_concurrent_claimers_never_share_a_delivery(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    ids = await pending(app, 50, admin_client, client)

    async def claimer() -> list[UUID]:
        claimed: list[UUID] = []
        while jobs := await claim(app, 20):
            claimed += [job.delivery_id for job in jobs]
        return claimed

    results = await asyncio.gather(*(claimer() for _ in range(5)))

    everything = [delivery_id for claimed in results for delivery_id in claimed]
    assert len(everything) == 50
    assert set(everything) == set(ids)
    counts = await fetch(
        app, "SELECT delivery_id, count(*) AS n FROM delivery_attempts GROUP BY delivery_id"
    )
    assert len(counts) == 50
    assert {row["n"] for row in counts} == {1}


async def test_batch_size_and_due_order(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    ids = await pending(app, 5, admin_client, client)
    now = datetime.now(UTC) - timedelta(minutes=10)
    # Reverse the creation order: due time, not creation time, decides.
    for position, delivery_id in enumerate(reversed(ids)):
        await _set_due(app, delivery_id, now + timedelta(seconds=position))

    jobs = await claim(app, 2)

    # The last two created are the first two due.
    assert {job.delivery_id for job in jobs} == {ids[-1], ids[-2]}


async def _set_due(app: FastAPI, delivery_id: UUID, when: datetime) -> None:
    async with app.state.engine.begin() as connection:
        await connection.execute(
            text("UPDATE deliveries SET next_attempt_at = :at WHERE id = :id"),
            {"at": when, "id": delivery_id},
        )


async def test_not_due_deliveries_are_not_claimed(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    [delivery_id] = await pending(app, 1, admin_client, client)
    await _set_due(app, delivery_id, datetime.now(UTC) + timedelta(hours=1))

    assert await claim(app) == []
    assert (await delivery(app, delivery_id))["status"] == "pending"


async def test_terminal_deliveries_are_not_claimed(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    done, dead = await pending(app, 2, admin_client, client)
    await finish_delivery(app, done, "succeeded")
    await finish_delivery(app, dead, "dead_letter")

    assert await claim(app) == []
    assert (await delivery(app, done))["status"] == "succeeded"
    assert (await delivery(app, dead))["status"] == "dead_letter"


async def test_disabled_destination_pauses_and_resumes(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint, [destination] = await setup_route(admin_client)
    await ingest(client, endpoint)
    [row] = await fetch(app, "SELECT id FROM deliveries")
    item = f"{API}/destinations/{destination['id']}"
    await admin_client.patch(item, json={"status": "disabled"})

    assert await claim(app) == []
    paused = await delivery(app, row["id"])
    assert paused["status"] == "pending"
    assert paused["attempt_count"] == 0
    assert await attempts_of(app, row["id"]) == []

    await admin_client.patch(item, json={"status": "active"})
    [job] = await claim(app)
    assert job.delivery_id == row["id"]


async def test_stale_finish_leaves_the_delivery_alone(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    [delivery_id] = await pending(app, 1, admin_client, client)
    [job] = await claim(app)
    # Another claim took the delivery over (what lease reclaim will do).
    async with app.state.engine.begin() as connection:
        await connection.execute(
            text("UPDATE deliveries SET attempt_count = 2 WHERE id = :id"), {"id": delivery_id}
        )

    async with app.state.sessionmaker() as session:
        owned = await finish(session, job, result_from_status(200, "ok", 5))

    assert owned is False
    row = await delivery(app, delivery_id)
    assert row["status"] == "processing"
    assert row["attempt_count"] == 2
    assert row["completed_at"] is None
    [attempt] = await attempts_of(app, delivery_id)
    assert attempt["outcome"] == AttemptOutcome.SUCCESS
    assert attempt["http_status"] == 200


async def test_finish_records_the_result_on_attempt_and_delivery(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    [delivery_id] = await pending(app, 1, admin_client, client)
    [job] = await claim(app)
    result: AttemptResult = result_from_status(400, "bad", 7)

    async with app.state.sessionmaker() as session:
        assert await finish(session, job, result) is True

    row = await delivery(app, delivery_id)
    assert row["status"] == "dead_letter"
    assert row["dead_letter_reason"] == "non_retryable_response"
    assert row["last_error_code"] == "http_400"
    assert row["lease_expires_at"] is None
    assert row["completed_at"] is not None
    [attempt] = await attempts_of(app, delivery_id)
    assert attempt["outcome"] == "permanent_error"
    assert attempt["response_excerpt"] == "bad"
    assert attempt["duration_ms"] == 7
    assert attempt["finished_at"] is not None
