"""What a retention batch and sweep delete, keep, log and count (spec `data-retention`)."""

import asyncio
import logging
from collections.abc import Callable
from typing import Any
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import Settings
from app.events.models import Event
from app.worker.retention import DELETE_LOCKED, LOCK_CANDIDATES, delete_batch, sweep
from tests.integration.delivery_helpers import (
    API,
    count_rows,
    deliveries_of,
    execute,
    fetch,
    setup_route,
)
from tests.integration.destination_helpers import assert_problem
from tests.integration.metrics_helpers import Delta
from tests.integration.retention_helpers import route, seed, stored_events

pytestmark = pytest.mark.usefixtures("fake_dns")

Capture = Callable[..., Any]
DELETED = ("webhook_events_deleted_total", ())
BASE_FIELDS = {"timestamp", "level", "service", "logger", "message"}


async def batch(app: FastAPI, size: int = 500, days: int = 7) -> tuple[int, int]:
    async with app.state.sessionmaker() as session:
        return await delete_batch(session, days, size)


async def run_sweep(app: FastAPI, settings: Settings) -> int:
    return await sweep(app.state.sessionmaker, settings, asyncio.Event())


async def replay(admin: AsyncClient, event_id: UUID, destination_id: str) -> Any:
    return await admin.post(
        f"{API}/events/{event_id}/replay", json={"destination_id": destination_id}
    )


# What is deleted and what is kept


async def test_old_event_is_deleted_with_its_history(
    app: FastAPI, admin_client: AsyncClient, settings: Settings
) -> None:
    endpoint_id, destination_id = await route(admin_client)
    [event_id] = await seed(
        app, endpoint_id, "8 days", 1, destination_id, ("succeeded",), attempts=2
    )
    [delivery] = await deliveries_of(app, str(event_id))

    assert await run_sweep(app, settings) == 1

    assert_problem(await admin_client.get(f"{API}/events/{event_id}"), 404)
    assert_problem(await admin_client.get(f"{API}/deliveries/{delivery['id']}"), 404)
    assert await count_rows(app, "deliveries") == 0
    assert await count_rows(app, "delivery_attempts") == 0


async def test_recent_event_is_kept(
    app: FastAPI, admin_client: AsyncClient, settings: Settings
) -> None:
    endpoint_id, destination_id = await route(admin_client)
    [event_id] = await seed(app, endpoint_id, "6 days", 1, destination_id, ("succeeded",))
    before = await deliveries_of(app, str(event_id))

    assert await run_sweep(app, settings) == 0

    assert (await admin_client.get(f"{API}/events/{event_id}")).status_code == 200
    assert await deliveries_of(app, str(event_id)) == before
    assert await count_rows(app, "delivery_attempts") == 1


async def test_boundary(app: FastAPI, admin_client: AsyncClient, settings: Settings) -> None:
    endpoint_id, _ = await route(admin_client)
    await seed(app, endpoint_id, "7 days 1 minute")
    [younger] = await seed(app, endpoint_id, "6 days 23 hours")

    await run_sweep(app, settings)

    assert await stored_events(app) == {younger}


async def test_old_event_with_a_pending_delivery_is_kept(
    app: FastAPI, admin_client: AsyncClient, settings: Settings
) -> None:
    endpoint_id, destination_id = await route(admin_client)
    [event_id] = await seed(
        app, endpoint_id, "30 days", 1, destination_id, ("succeeded", "pending")
    )
    before = await deliveries_of(app, str(event_id))

    await run_sweep(app, settings)

    assert await stored_events(app) == {event_id}
    assert await deliveries_of(app, str(event_id)) == before


@pytest.mark.parametrize("status", ["pending", "processing", "retry_scheduled"])
async def test_non_terminal_status_keeps_the_event(
    app: FastAPI, admin_client: AsyncClient, settings: Settings, status: str
) -> None:
    endpoint_id, destination_id = await route(admin_client)
    await execute(app, "UPDATE destinations SET status = 'disabled'")
    [event_id] = await seed(app, endpoint_id, "30 days", 1, destination_id, (status,))

    await run_sweep(app, settings)

    assert await stored_events(app) == {event_id}


@pytest.mark.parametrize("deliveries", [("succeeded",), ("dead_letter",), ("cancelled",), ()])
async def test_terminal_status_or_no_delivery_lets_the_event_go(
    app: FastAPI, admin_client: AsyncClient, settings: Settings, deliveries: tuple[str, ...]
) -> None:
    endpoint_id, destination_id = await route(admin_client)
    await seed(app, endpoint_id, "30 days", 1, destination_id, deliveries)

    await run_sweep(app, settings)

    assert await stored_events(app) == set()


async def test_kept_event_goes_once_its_delivery_is_cancelled(
    app: FastAPI, admin_client: AsyncClient, settings: Settings
) -> None:
    endpoint_id, destination_id = await route(admin_client)
    [event_id] = await seed(app, endpoint_id, "30 days", 1, destination_id, ("retry_scheduled",))
    assert await run_sweep(app, settings) == 0
    [delivery] = await deliveries_of(app, str(event_id))

    response = await admin_client.post(f"{API}/deliveries/{delivery['id']}/cancel")
    assert response.status_code == 200, response.text

    assert await run_sweep(app, settings) == 1


async def test_endpoint_status_does_not_matter(
    app: FastAPI, admin_client: AsyncClient, settings: Settings
) -> None:
    for status in ("active", "disabled", "revoked"):
        endpoint_id, _ = await route(admin_client)
        await seed(app, endpoint_id)
        await execute(
            app,
            "UPDATE ingest_endpoints SET status = CAST(:status AS text)::endpoint_status, "
            "revoked_at = CASE WHEN CAST(:status AS text) = 'revoked' THEN now() END "
            "WHERE id = :id",
            status=status,
            id=UUID(endpoint_id),
        )
    before = await fetch(app, "SELECT * FROM ingest_endpoints ORDER BY id")

    assert await run_sweep(app, settings) == 3

    assert await fetch(app, "SELECT * FROM ingest_endpoints ORDER BY id") == before


async def test_projects_endpoints_and_destinations_survive(
    app: FastAPI, admin_client: AsyncClient, settings: Settings
) -> None:
    endpoint, [destination] = await setup_route(admin_client)
    await seed(app, endpoint["id"], "30 days", 1, destination["id"], ("succeeded",))

    assert await run_sweep(app, settings) == 1

    for path in (
        f"projects/{destination['project_id']}",
        f"endpoints/{endpoint['id']}",
        f"destinations/{destination['id']}",
    ):
        assert (await admin_client.get(f"{API}/{path}")).status_code == 200


# Batches


async def test_a_batch_deletes_the_oldest_first(app: FastAPI, admin_client: AsyncClient) -> None:
    endpoint_id, _ = await route(admin_client)
    [youngest] = await seed(app, endpoint_id, "10 days")
    await seed(app, endpoint_id, "30 days")
    await seed(app, endpoint_id, "20 days")

    assert await batch(app, size=2) == (2, 2)

    assert await stored_events(app) == {youngest}


async def test_concurrent_sweeps_get_different_events(
    app: FastAPI, admin_client: AsyncClient
) -> None:
    endpoint_id, _ = await route(admin_client)
    await seed(app, endpoint_id, count=10)
    parameters = {"retention_days": 7, "batch_size": 5}

    async with app.state.sessionmaker() as first, app.state.sessionmaker() as second:
        ids = list(await first.scalars(LOCK_CANDIDATES, parameters))
        # A wait on the first transaction would fail here instead of hanging.
        await second.execute(text("SET LOCAL lock_timeout = '1s'"))
        others = list(await second.scalars(LOCK_CANDIDATES, parameters))

        assert len(ids) == len(others) == 5
        assert not set(ids) & set(others)
        await first.execute(DELETE_LOCKED, {"ids": ids})
        await second.execute(DELETE_LOCKED, {"ids": others})
        await first.commit()
        await second.commit()

    assert await stored_events(app) == set()


# Replay racing with retention


async def test_replay_in_progress_keeps_the_event(app: FastAPI, admin_client: AsyncClient) -> None:
    endpoint_id, destination_id = await route(admin_client)
    [event_id] = await seed(app, endpoint_id, "30 days", 1, destination_id, ("dead_letter",))

    async with app.state.sessionmaker() as blocker:
        # Holds the replay between reading the event and committing: it needs the destination.
        await blocker.execute(text("SELECT id FROM destinations FOR UPDATE"))
        request = asyncio.create_task(replay(admin_client, event_id, destination_id))
        await asyncio.sleep(0.5)
        assert not request.done()

        assert await batch(app) == (0, 0)

        await blocker.rollback()
    response = await asyncio.wait_for(request, timeout=5)

    assert response.status_code == 201, response.text
    assert await batch(app) == (0, 0)
    statuses = [row["status"] for row in await deliveries_of(app, str(event_id))]
    assert statuses == ["dead_letter", "pending"]


async def test_event_locked_for_key_share_is_skipped(
    app: FastAPI, admin_client: AsyncClient
) -> None:
    endpoint_id, _ = await route(admin_client)
    [event_id] = await seed(app, endpoint_id)

    async with app.state.sessionmaker() as reader:
        await reader.execute(
            select(Event.id).where(Event.id == event_id).with_for_update(read=True, key_share=True)
        )

        assert await batch(app) == (0, 0)

    assert await stored_events(app) == {event_id}


async def test_replay_waits_for_the_sweep_and_answers_404(
    app: FastAPI, admin_client: AsyncClient
) -> None:
    endpoint_id, destination_id = await route(admin_client)
    [event_id] = await seed(app, endpoint_id, "30 days", 1, destination_id, ("dead_letter",))

    async with app.state.sessionmaker() as sweeper:
        ids = list(await sweeper.scalars(LOCK_CANDIDATES, {"retention_days": 7, "batch_size": 5}))
        assert ids == [event_id]
        request = asyncio.create_task(replay(admin_client, event_id, destination_id))
        await asyncio.sleep(0.5)
        assert not request.done()

        await sweeper.execute(DELETE_LOCKED, {"ids": ids})
        await sweeper.commit()
    response = await asyncio.wait_for(request, timeout=5)

    assert_problem(response, 404)
    assert await count_rows(app, "deliveries") == 0


async def test_replay_of_a_deleted_event(app: FastAPI, admin_client: AsyncClient) -> None:
    endpoint_id, destination_id = await route(admin_client)
    [event_id] = await seed(app, endpoint_id)
    assert await batch(app) == (1, 1)

    assert_problem(await replay(admin_client, event_id, destination_id), 404)


# Records and counter


async def test_completed_record_and_counter(
    app: FastAPI, admin_client: AsyncClient, settings: Settings, log_lines: Capture
) -> None:
    endpoint_id, destination_id = await route(admin_client)
    await seed(app, endpoint_id, count=3)
    await seed(app, endpoint_id, "30 days", 1, destination_id, ("succeeded", "succeeded"))
    lines = log_lines(logging.INFO, "worker")
    delta = Delta()

    await run_sweep(app, settings.model_copy(update={"retention_batch_size": 3}))

    [record] = lines("retention.completed")
    assert record["level"] == "INFO"
    assert record["deleted_count"] == 4
    assert isinstance(record["duration_ms"], int)
    assert set(record) == BASE_FIELDS | {"deleted_count", "duration_ms"}
    assert delta.changes() == {DELETED: 4}


async def test_nothing_to_delete(
    app: FastAPI, admin_client: AsyncClient, settings: Settings, log_lines: Capture
) -> None:
    endpoint_id, destination_id = await route(admin_client)
    await seed(app, endpoint_id, "30 days", 1, destination_id, ("pending",))
    lines = log_lines(logging.INFO, "worker")
    delta = Delta()

    await run_sweep(app, settings)

    [record] = lines("retention.completed")
    assert record["deleted_count"] == 0
    assert delta.changes() == {}


async def test_records_hold_no_data(
    app: FastAPI,
    client: AsyncClient,
    admin_client: AsyncClient,
    settings: Settings,
    log_lines: Capture,
) -> None:
    endpoint, _ = await setup_route(
        admin_client, url="https://hooks.example.com/path?key=url-marker-777"
    )
    response = await client.post(
        f"/ingest/{endpoint['token']}",
        content=b"payload-marker-555",
        headers={"X-Event-Id": "provider-id-999"},
    )
    event_id = response.json()["event_id"]
    [delivery] = await deliveries_of(app, event_id)
    await execute(app, "UPDATE deliveries SET status = 'succeeded', completed_at = now()")
    await execute(app, "UPDATE events SET received_at = now() - interval '8 days'")
    lines = log_lines(logging.DEBUG, "worker")

    assert await run_sweep(app, settings) == 1

    written = "\n".join(
        str(record) for record in lines() if record["logger"] == "app.worker.retention"
    )
    assert written
    for marker in (
        event_id,
        str(delivery["id"]),
        "payload-marker-555",
        "provider-id-999",
        "url-marker-777",
        "hooks.example.com",
    ):
        assert marker not in written


async def test_failed_sweep_is_not_counted(settings: Settings, log_lines: Capture) -> None:
    engine = create_async_engine("postgresql+asyncpg://u:p@127.0.0.1:1/db")
    lines = log_lines(logging.INFO, "worker")
    delta = Delta()

    assert await sweep(async_sessionmaker(engine), settings, asyncio.Event()) == 0
    await engine.dispose()

    [record] = lines("retention.failed")
    assert (record["level"], record["deleted_count"]) == ("WARNING", 0)
    assert record["error_type"]
    assert lines("retention.completed") == []
    assert delta.changes() == {}
