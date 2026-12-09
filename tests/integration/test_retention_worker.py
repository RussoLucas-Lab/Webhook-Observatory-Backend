"""Retention inside the running worker: timer, disabling, failures and shutdown."""

import asyncio
import logging
import time
from collections.abc import Callable
from typing import Any

import httpx
import pytest
import respx
from fastapi import FastAPI
from httpx import AsyncClient

from app.config import Settings
from app.worker import retention
from app.worker.__main__ import run
from tests.integration.delivery_helpers import (
    DESTINATION_URL,
    count_rows,
    fetch,
    ingest,
    setup_route,
)
from tests.integration.retention_helpers import route, seed, stored_events
from tests.integration.test_worker_metrics import free_port
from tests.integration.worker_helpers import run_worker

pytestmark = pytest.mark.usefixtures("fake_dns")

Capture = Callable[..., Any]


@pytest.fixture
def worker_settings(settings: Settings) -> Settings:
    return settings.model_copy(update={"worker_poll_interval_seconds": 0.05})


def logged(lines: Any, message: str) -> Callable[[], Any]:
    async def done() -> bool:
        return bool(lines(message))

    return done


def fail_on_call(monkeypatch: pytest.MonkeyPatch, number: int) -> None:
    """Make that call of `delete_batch` fail as a lost connection would."""
    real = retention.delete_batch
    calls = 0

    async def flaky(*args: Any) -> tuple[int, int]:
        nonlocal calls
        calls += 1
        if calls == number:
            raise OSError("connect to db.internal:5432 as secret-user:secret-password failed")
        return await real(*args)

    monkeypatch.setattr(retention, "delete_batch", flaky)


async def delivery_succeeded(app: FastAPI) -> bool:
    return bool(await fetch(app, "SELECT id FROM deliveries WHERE status = 'succeeded'"))


async def test_sweep_at_start_up(
    app: FastAPI, admin_client: AsyncClient, worker_settings: Settings, log_lines: Capture
) -> None:
    endpoint_id, _ = await route(admin_client)
    await seed(app, endpoint_id, "8 days")
    lines = log_lines(logging.INFO, "worker")

    await run_worker(worker_settings, logged(lines, "retention.completed"))

    assert await stored_events(app) == set()
    [record] = lines("retention.completed")
    assert record["deleted_count"] == 1


async def test_deliveries_flow_while_a_sweep_runs(
    app: FastAPI,
    client: AsyncClient,
    admin_client: AsyncClient,
    worker_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    endpoint, _ = await setup_route(admin_client)
    await seed(app, endpoint["id"], count=500)
    await ingest(client, endpoint)
    real = retention.delete_batch
    delivered = asyncio.Event()
    calls = 0

    async def held(*args: Any) -> tuple[int, int]:
        # The sweep stops after its first batch until the delivery is through.
        nonlocal calls
        calls += 1
        if calls > 1:
            await delivered.wait()
        return await real(*args)

    monkeypatch.setattr(retention, "delete_batch", held)

    async def done() -> bool:
        if not delivered.is_set():
            if await delivery_succeeded(app):
                assert await count_rows(app, "events") > 1
                delivered.set()
            return False
        return await count_rows(app, "events") == 1

    with respx.mock:
        respx.post(DESTINATION_URL).respond(200)
        await run_worker(worker_settings.model_copy(update={"retention_batch_size": 10}), done)


async def test_disabled_retention_keeps_everything(
    app: FastAPI, admin_client: AsyncClient, worker_settings: Settings, log_lines: Capture
) -> None:
    endpoint_id, destination_id = await route(admin_client)
    [event_id] = await seed(app, endpoint_id, "400 days", 1, destination_id, ("succeeded",))
    lines = log_lines(logging.INFO, "worker")
    started = time.monotonic()

    async def later() -> bool:
        return time.monotonic() - started > 0.3

    await run_worker(worker_settings.model_copy(update={"retention_days": 0}), later)

    assert await stored_events(app) == {event_id}
    assert len(lines("retention.disabled")) == 1
    assert lines("retention.completed") == []


async def test_several_batches_in_one_sweep(
    app: FastAPI, admin_client: AsyncClient, worker_settings: Settings, log_lines: Capture
) -> None:
    endpoint_id, _ = await route(admin_client)
    await seed(app, endpoint_id, count=5)
    lines = log_lines(logging.INFO, "worker")
    settings = worker_settings.model_copy(update={"retention_batch_size": 2})

    await run_worker(settings, logged(lines, "retention.completed"))

    assert await stored_events(app) == set()
    assert lines("retention.completed")[0]["deleted_count"] == 5


async def test_earlier_batches_survive_a_failure(
    app: FastAPI,
    admin_client: AsyncClient,
    worker_settings: Settings,
    log_lines: Capture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    endpoint_id, _ = await route(admin_client)
    await seed(app, endpoint_id, count=5)
    fail_on_call(monkeypatch, 2)
    lines = log_lines(logging.INFO, "worker")
    settings = worker_settings.model_copy(update={"retention_batch_size": 2})

    await run_worker(settings, logged(lines, "retention.failed"))

    assert await count_rows(app, "events") == 3
    [record] = lines("retention.failed")
    assert record["deleted_count"] == 2


async def test_failure_does_not_stop_the_worker(
    app: FastAPI,
    client: AsyncClient,
    admin_client: AsyncClient,
    worker_settings: Settings,
    log_lines: Capture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    endpoint, _ = await setup_route(admin_client)
    await seed(app, endpoint["id"])
    await ingest(client, endpoint)
    fail_on_call(monkeypatch, 1)
    lines = log_lines(logging.INFO, "worker")
    # Below the validated minimum on purpose: the test needs the next sweep soon.
    settings = worker_settings.model_copy(update={"retention_interval_seconds": 0.2})

    async def done() -> bool:
        return await count_rows(app, "events") == 1 and await delivery_succeeded(app)

    with respx.mock:
        respx.post(DESTINATION_URL).respond(200)
        await run_worker(settings, done)

    [record] = lines("retention.failed")
    assert (record["level"], record["error_type"]) == ("WARNING", "OSError")
    for secret in ("db.internal", "secret-user", "secret-password"):
        assert secret not in lines.text


async def stop_and_time(task: "asyncio.Task[None]", stop: asyncio.Event) -> float:
    started = time.monotonic()
    stop.set()
    await asyncio.wait_for(task, timeout=15)
    return time.monotonic() - started


async def test_stop_during_the_wait_between_sweeps(
    app: FastAPI, worker_settings: Settings, log_lines: Capture
) -> None:
    lines = log_lines(logging.INFO, "worker")
    stop = asyncio.Event()
    task = asyncio.create_task(run(worker_settings, stop))
    async with asyncio.timeout(10):
        while not lines("retention.completed"):  # noqa: ASYNC110
            await asyncio.sleep(0.02)

    assert await stop_and_time(task, stop) < 1
    assert len(lines("worker.stopping")) == 1


async def test_stop_during_a_sweep(
    app: FastAPI, admin_client: AsyncClient, worker_settings: Settings
) -> None:
    endpoint_id, destination_id = await route(admin_client)
    await seed(app, endpoint_id, "30 days", 1000, destination_id, ("succeeded",))
    stop = asyncio.Event()
    settings = worker_settings.model_copy(update={"retention_batch_size": 1})
    task = asyncio.create_task(run(settings, stop))
    async with asyncio.timeout(10):
        while await count_rows(app, "events") == 1000:  # noqa: ASYNC110
            await asyncio.sleep(0.01)

    assert await stop_and_time(task, stop) < 1

    left = await count_rows(app, "events")
    assert 0 < left < 1000
    assert await count_rows(app, "deliveries") == left
    assert await count_rows(app, "delivery_attempts") == left


async def test_worker_port_serves_the_counter(app: FastAPI, worker_settings: Settings) -> None:
    with free_port() as port:
        pass
    answers: list[httpx.Response] = []

    async def scraped() -> bool:
        try:
            async with httpx.AsyncClient() as http:
                answers.append(await http.get(f"http://127.0.0.1:{port}/metrics"))
        except httpx.TransportError:
            return False
        return True

    await run_worker(worker_settings.model_copy(update={"worker_metrics_port": port}), scraped)

    assert "# TYPE webhook_events_deleted_total counter" in answers[0].text
