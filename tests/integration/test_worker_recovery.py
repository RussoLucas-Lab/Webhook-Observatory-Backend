"""Expired leases (ADR-0009): a dead or stalled worker cannot lose a delivery."""

import asyncio
import logging
from typing import Any
from uuid import UUID

import httpx
import pytest
import respx
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.exc import OperationalError

from app.config import Settings
from app.worker import __main__ as worker_main
from app.worker.claim import Batch, claim_batch
from tests.integration.delivery_helpers import (
    DESTINATION_URL,
    attempts_of,
    delivery_row,
    execute,
    expire_leases,
    fetch,
    ingest,
    setup_route,
)
from tests.integration.worker_helpers import drain, run_worker

pytestmark = pytest.mark.usefixtures("fake_dns")


@pytest.fixture
def worker_settings(settings: Settings) -> Settings:
    return settings.model_copy(update={"worker_poll_interval_seconds": 0.05})


async def claim(app: FastAPI, batch_size: int = 10) -> Batch:
    async with app.state.sessionmaker() as session:
        return await claim_batch(session, batch_size, 60)


async def abandoned_by_a_dead_worker(
    app: FastAPI,
    client: AsyncClient,
    admin: AsyncClient,
    count: int = 1,
    max_attempts: int = 5,
) -> list[UUID]:
    """Claimed, never finished, lease over: what a killed worker leaves behind."""
    endpoint, _ = await setup_route(admin, max_attempts=max_attempts)
    for _ in range(count):
        await ingest(client, endpoint)
    batch = await claim(app, count)
    await expire_leases(app)
    return [job.delivery_id for job in batch.jobs]


async def test_worker_killed_during_the_call(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient, worker_settings: Settings
) -> None:
    [delivery_id] = await abandoned_by_a_dead_worker(app, client, admin_client)

    with respx.mock:
        route = respx.post(DESTINATION_URL).respond(200)
        await drain(app, worker_settings)

    headers = route.calls.last.request.headers
    assert route.call_count == 1
    assert headers["x-webhook-observatory-attempt"] == "2"
    assert headers["idempotency-key"] == str(delivery_id)
    row = await delivery_row(app, delivery_id)
    assert (row["status"], row["attempt_count"]) == ("succeeded", 2)
    first, second = await attempts_of(app, delivery_id)
    assert first["outcome"] == "abandoned"
    assert first["error_code"] == "lease_expired"
    assert first["error_message"] == "The worker did not report a result before its lease expired."
    assert first["finished_at"] is not None
    assert first["http_status"] is None
    assert first["response_excerpt"] is None
    assert first["duration_ms"] is None
    assert second["outcome"] == "success"


async def test_lease_not_yet_expired_is_left_alone(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint, _ = await setup_route(admin_client)
    await ingest(client, endpoint)
    [job] = (await claim(app)).jobs
    before = await delivery_row(app, job.delivery_id)

    batch = await claim(app)

    assert batch == Batch([], [])
    assert await delivery_row(app, job.delivery_id) == before
    [attempt] = await attempts_of(app, job.delivery_id)
    assert attempt["outcome"] == "in_progress"


async def test_expired_on_the_last_attempt_is_dead_lettered(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    [delivery_id] = await abandoned_by_a_dead_worker(app, client, admin_client, max_attempts=1)

    batch = await claim(app)

    assert batch.jobs == []
    [recovered] = batch.recovered
    assert (recovered.delivery_id, recovered.status) == (delivery_id, "dead_letter")
    row = await delivery_row(app, delivery_id)
    assert row["status"] == "dead_letter"
    assert row["dead_letter_reason"] == "max_attempts_exhausted"
    assert row["last_error_code"] == "lease_expired"
    assert row["completed_at"] is not None
    assert row["lease_expires_at"] is None
    [attempt] = await attempts_of(app, delivery_id)
    assert attempt["outcome"] == "abandoned"


async def test_expired_lease_of_a_disabled_destination(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    [delivery_id] = await abandoned_by_a_dead_worker(app, client, admin_client)
    await execute(app, "UPDATE destinations SET status = 'disabled'")

    batch = await claim(app)

    assert batch.jobs == []
    row = await delivery_row(app, delivery_id)
    assert (row["status"], row["attempt_count"]) == ("retry_scheduled", 1)
    assert row["lease_expires_at"] is None
    [attempt] = await attempts_of(app, delivery_id)
    assert attempt["outcome"] == "abandoned"


async def test_concurrent_claimers_recover_each_delivery_once(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    ids = await abandoned_by_a_dead_worker(app, client, admin_client, count=10)

    batches = await asyncio.gather(*(claim(app) for _ in range(3)))

    recovered = [item.delivery_id for batch in batches for item in batch.recovered]
    claimed = [job.delivery_id for batch in batches for job in batch.jobs]
    assert sorted(recovered) == sorted(ids)
    # A claimer may skip rows another one holds; a later iteration picks up what is left.
    claimed += [job.delivery_id for job in (await claim(app)).jobs]
    assert sorted(claimed) == sorted(ids)


async def test_three_workers_send_each_recovered_delivery_once(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient, worker_settings: Settings
) -> None:
    ids = await abandoned_by_a_dead_worker(app, client, admin_client, count=10)

    async def all_succeeded() -> bool:
        rows = await fetch(app, "SELECT id FROM deliveries WHERE status = 'succeeded'")
        return len(rows) == 10

    with respx.mock:
        route = respx.post(DESTINATION_URL).respond(200)
        await asyncio.gather(*(run_worker(worker_settings, all_succeeded) for _ in range(3)))

    assert route.call_count == 10
    for delivery_id in ids:
        outcomes = [attempt["outcome"] for attempt in await attempts_of(app, delivery_id)]
        assert outcomes == ["abandoned", "success"]


async def test_database_down_while_recording_a_result(
    app: FastAPI,
    client: AsyncClient,
    admin_client: AsyncClient,
    worker_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    endpoint, _ = await setup_route(admin_client, max_attempts=5)
    await ingest(client, endpoint)
    real_finish = worker_main.finish
    failures = [OperationalError("UPDATE", None, Exception("database is down"))]

    async def flaky(*args: Any, **kwargs: Any) -> Any:
        if failures:
            raise failures.pop()
        return await real_finish(*args, **kwargs)

    monkeypatch.setattr(worker_main, "finish", flaky)
    caplog.set_level(logging.INFO, logger="app.worker")

    async def delivered() -> bool:
        if "worker.finish_failed" not in caplog.text:
            return False
        [row] = await fetch(app, "SELECT status, attempt_count FROM deliveries")
        # Only the first claim: expiring the second one would race with its finish.
        if row["status"] == "processing" and row["attempt_count"] == 1:
            await expire_leases(app)
        return row["status"] == "succeeded"

    with respx.mock:
        route = respx.post(DESTINATION_URL).respond(200)
        await run_worker(worker_settings, delivered)

    keys = {call.request.headers["idempotency-key"] for call in route.calls}
    assert route.call_count == 2
    assert len(keys) == 1
    assert "delivery.lease_expired" in caplog.text
    [row] = await fetch(app, "SELECT * FROM deliveries")
    assert row["attempt_count"] == 2
    outcomes = [attempt["outcome"] for attempt in await attempts_of(app, row["id"])]
    assert outcomes == ["abandoned", "success"]


async def test_connection_closed_before_a_response_is_retried(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient, worker_settings: Settings
) -> None:
    endpoint, _ = await setup_route(admin_client)
    await ingest(client, endpoint)
    fast = worker_settings.model_copy(update={"retry_base_delay_seconds": 0.05})

    async def delivered() -> bool:
        [row] = await fetch(app, "SELECT status FROM deliveries")
        return row["status"] == "succeeded"

    with respx.mock:
        respx.post(DESTINATION_URL).mock(
            side_effect=[httpx.RemoteProtocolError("closed"), httpx.Response(200)]
        )
        await run_worker(fast, delivered)

    [row] = await fetch(app, "SELECT id FROM deliveries")
    first, second = await attempts_of(app, row["id"])
    assert (first["outcome"], first["error_code"]) == ("retryable_error", "request_error")
    assert first["http_status"] is None
    assert second["outcome"] == "success"
