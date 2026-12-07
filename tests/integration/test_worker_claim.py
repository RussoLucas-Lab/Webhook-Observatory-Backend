"""Claiming and finishing deliveries (ADR-0008), without sending anything."""

import asyncio
from dataclasses import replace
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
from app.worker.retry import decide
from tests.integration.delivery_helpers import (
    API,
    attempts_of,
    delivery_row,
    execute,
    expire_leases,
    fetch,
    finish_delivery,
    ingest,
    make_due,
    setup_route,
)

pytestmark = pytest.mark.usefixtures("fake_dns")

LEASE = 60


async def claim(app: FastAPI, batch_size: int = 10) -> list[Job]:
    async with app.state.sessionmaker() as session:
        return (await claim_batch(session, batch_size, LEASE)).jobs


async def record(app: FastAPI, job: Job, result: AttemptResult, cap: float = 900) -> bool:
    """Transaction 2 as the worker runs it, with the default retry settings."""
    decision = decide(result, job.attempt_number, job.max_attempts, base=5, cap=cap)
    async with app.state.sessionmaker() as session:
        return await finish(session, job, result, decision)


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
        # Uncommitted: the locks stay.
        held = (await claim_in_transaction(holder, 2, LEASE)).jobs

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
    await execute(
        app,
        "UPDATE deliveries SET status = 'retry_scheduled' WHERE id = ANY(:ids)",
        ids=ids[::2],
    )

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

    owned = await record(app, job, result_from_status(200, "ok", 5))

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

    assert await record(app, job, result) is True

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


# Retries


async def retrying(
    app: FastAPI,
    client: AsyncClient,
    admin: AsyncClient,
    failed_attempts: int,
    max_attempts: int = 10,
) -> Job:
    """A claimed job after `failed_attempts` attempts that each got a 503."""
    endpoint, _ = await setup_route(admin, max_attempts=max_attempts)
    await ingest(client, endpoint)
    for _ in range(failed_attempts):
        [job] = await claim(app)
        await record(app, job, result_from_status(503, "down", 1))
        await make_due(app)
    [job] = await claim(app)
    return job


async def wait_after_attempt(app: FastAPI, job: Job) -> float:
    """Seconds between the attempt's `finished_at` and the delivery's `next_attempt_at`."""
    row = await delivery_row(app, job.delivery_id)
    attempts = await attempts_of(app, job.delivery_id)
    return (row["next_attempt_at"] - attempts[-1]["finished_at"]).total_seconds()


async def test_due_retry_is_claimed_as_the_next_attempt(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    [delivery_id] = await pending(app, 1, admin_client, client)
    [first] = await claim(app)
    await record(app, first, result_from_status(503, "down", 1))
    [before] = await attempts_of(app, delivery_id)
    await make_due(app)

    [job] = await claim(app)

    assert job.attempt_number == 2
    assert (await delivery_row(app, delivery_id))["status"] == "processing"
    attempts = await attempts_of(app, delivery_id)
    assert attempts[0] == before
    assert (attempts[1]["attempt_number"], attempts[1]["outcome"]) == (2, "in_progress")


async def test_retry_not_yet_due_is_not_claimed(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    [delivery_id] = await pending(app, 1, admin_client, client)
    [job] = await claim(app)
    await record(app, job, result_from_status(503, "down", 1))

    assert await claim(app) == []
    assert (await delivery_row(app, delivery_id))["status"] == "retry_scheduled"
    assert len(await attempts_of(app, delivery_id)) == 1


async def test_cancelled_delivery_is_not_claimed(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    [delivery_id] = await pending(app, 1, admin_client, client)
    await finish_delivery(app, delivery_id, "cancelled")

    assert await claim(app) == []
    assert (await delivery_row(app, delivery_id))["status"] == "cancelled"


async def test_disabled_destination_pauses_a_scheduled_retry(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    job = await retrying(app, client, admin_client, 0)
    await record(app, job, result_from_status(503, "down", 1))
    await make_due(app)
    await execute(app, "UPDATE destinations SET status = 'disabled'")

    assert await claim(app) == []
    row = await delivery_row(app, job.delivery_id)
    assert (row["status"], row["attempt_count"]) == ("retry_scheduled", 1)


async def test_finish_schedules_a_retry(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    job = await retrying(app, client, admin_client, 0, max_attempts=5)

    assert await record(app, job, result_from_status(503, "down", 1)) is True

    row = await delivery_row(app, job.delivery_id)
    assert row["status"] == "retry_scheduled"
    assert row["last_error_code"] == "http_503"
    assert row["lease_expires_at"] is None
    assert row["completed_at"] is None
    assert row["dead_letter_reason"] is None
    assert 5 <= await wait_after_attempt(app, job) <= 6


@pytest.mark.parametrize(
    ("failed", "retry_after", "cap", "low", "high"),
    [
        (2, None, 900, 20, 24),
        (5, None, 30, 30, 36),
        (0, 120, 900, 120, 144),
        (0, 86_400, 900, 900, 1080),
        (2, 2, 900, 20, 24),
    ],
)
async def test_retry_delay_is_applied_on_the_database_clock(
    app: FastAPI,
    client: AsyncClient,
    admin_client: AsyncClient,
    failed: int,
    retry_after: float | None,
    cap: float,
    low: float,
    high: float,
) -> None:
    job = await retrying(app, client, admin_client, failed)
    result = replace(result_from_status(429, "", 1), retry_after=retry_after)

    await record(app, job, result, cap=cap)

    assert low <= await wait_after_attempt(app, job) <= high


async def test_last_retryable_failure_is_dead_lettered(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    job = await retrying(app, client, admin_client, 2, max_attempts=3)

    await record(app, job, result_from_status(503, "down", 1))

    row = await delivery_row(app, job.delivery_id)
    assert (row["status"], row["attempt_count"]) == ("dead_letter", 3)
    assert row["dead_letter_reason"] == "max_attempts_exhausted"
    assert row["last_error_code"] == "http_503"
    assert row["completed_at"] is not None
    assert row["lease_expires_at"] is None


async def test_permanent_failure_ignores_remaining_attempts(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    job = await retrying(app, client, admin_client, 1)

    await record(app, job, result_from_status(410, "", 1))

    row = await delivery_row(app, job.delivery_id)
    assert (row["status"], row["attempt_count"]) == ("dead_letter", 2)
    assert row["dead_letter_reason"] == "non_retryable_response"


async def test_success_after_a_retry_clears_the_error(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    job = await retrying(app, client, admin_client, 1)

    await record(app, job, result_from_status(200, "ok", 1))

    row = await delivery_row(app, job.delivery_id)
    assert (row["status"], row["attempt_count"]) == ("succeeded", 2)
    assert row["last_error_code"] is None
    assert row["completed_at"] is not None


# Fencing after lease recovery


async def test_late_result_after_recovery_only_touches_its_own_attempt(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    [delivery_id] = await pending(app, 1, admin_client, client)
    [stalled] = await claim(app)
    await expire_leases(app)
    [newer] = await claim(app)
    before = await delivery_row(app, delivery_id)

    assert await record(app, stalled, result_from_status(200, "ok", 5)) is False

    assert newer.attempt_number == 2
    assert await delivery_row(app, delivery_id) == before
    first, second = await attempts_of(app, delivery_id)
    assert (first["outcome"], first["http_status"], first["error_code"]) == ("success", 200, None)
    assert second["outcome"] == "in_progress"


async def test_late_failure_cannot_undo_a_success(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    [delivery_id] = await pending(app, 1, admin_client, client)
    [stalled] = await claim(app)
    await expire_leases(app)
    [newer] = await claim(app)
    await record(app, newer, result_from_status(200, "ok", 5))

    assert await record(app, stalled, result_from_status(500, "", 5)) is False

    row = await delivery_row(app, delivery_id)
    assert (row["status"], row["last_error_code"]) == ("succeeded", None)
