"""Ingest creates the deliveries of an event in the event's own transaction."""

from typing import Any

import pytest
import respx
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from tests.integration.delivery_helpers import (
    API,
    count_rows,
    create_destination,
    create_endpoint,
    create_project,
    deliveries_of,
    fetch,
    ingest,
    link,
    setup_route,
)

pytestmark = pytest.mark.usefixtures("fake_dns")


async def test_one_delivery_per_active_linked_destination(
    client: AsyncClient, admin_client: AsyncClient, app: FastAPI
) -> None:
    project_id = await create_project(admin_client)
    endpoint = await create_endpoint(admin_client, project_id)
    active = [await create_destination(admin_client, project_id, name=f"D{n}") for n in (1, 2)]
    disabled = await create_destination(admin_client, project_id, name="D3")
    await create_destination(admin_client, project_id, name="D4 (not linked)")
    for destination in (*active, disabled):
        await link(admin_client, endpoint, destination)
    await admin_client.patch(f"{API}/destinations/{disabled['id']}", json={"status": "disabled"})

    event_id = await ingest(client, endpoint)

    rows = await deliveries_of(app, event_id)
    assert {str(row["destination_id"]) for row in rows} == {d["id"] for d in active}
    assert {row["status"] for row in rows} == {"pending"}
    assert {row["attempt_count"] for row in rows} == {0}


async def test_no_links_means_no_deliveries(
    client: AsyncClient, admin_client: AsyncClient, app: FastAPI
) -> None:
    endpoint = await create_endpoint(admin_client, await create_project(admin_client))

    event_id = await ingest(client, endpoint)

    assert await deliveries_of(app, event_id) == []


async def test_delivery_fields(
    client: AsyncClient, admin_client: AsyncClient, app: FastAPI
) -> None:
    endpoint, _ = await setup_route(admin_client, max_attempts=3)

    event_id = await ingest(client, endpoint)

    [delivery] = await deliveries_of(app, event_id)
    [event] = await fetch(
        app, "SELECT received_at FROM events WHERE id = :id", id=delivery["event_id"]
    )
    assert delivery["status"] == "pending"
    assert delivery["attempt_count"] == 0
    assert delivery["max_attempts"] == 3
    assert delivery["next_attempt_at"] == event["received_at"]
    assert delivery["is_replay"] is False
    assert delivery["lease_expires_at"] is None
    assert delivery["completed_at"] is None


async def test_max_attempts_is_a_snapshot(
    client: AsyncClient, admin_client: AsyncClient, app: FastAPI
) -> None:
    endpoint, [destination] = await setup_route(admin_client, max_attempts=3)
    event_id = await ingest(client, endpoint)

    await admin_client.patch(f"{API}/destinations/{destination['id']}", json={"max_attempts": 7})

    [delivery] = await deliveries_of(app, event_id)
    assert delivery["max_attempts"] == 3


async def test_disabled_destination_gets_nothing_new(
    client: AsyncClient, admin_client: AsyncClient, app: FastAPI
) -> None:
    endpoint, [destination] = await setup_route(admin_client)
    first = await ingest(client, endpoint)

    response = await admin_client.patch(
        f"{API}/destinations/{destination['id']}", json={"status": "disabled"}
    )
    assert response.status_code == 200
    second = await ingest(client, endpoint)

    assert len(await deliveries_of(app, first)) == 1
    assert await deliveries_of(app, second) == []


async def test_unlinked_destination_gets_nothing_new(
    client: AsyncClient, admin_client: AsyncClient, app: FastAPI
) -> None:
    endpoint, [destination] = await setup_route(admin_client)
    first = await ingest(client, endpoint)

    await admin_client.delete(f"{API}/endpoints/{endpoint['id']}/destinations/{destination['id']}")
    second = await ingest(client, endpoint)

    assert len(await deliveries_of(app, first)) == 1
    assert await deliveries_of(app, second) == []


async def test_event_and_deliveries_are_atomic(admin_client: AsyncClient, app: FastAPI) -> None:
    endpoint, _ = await setup_route(admin_client)
    # Makes the delivery INSERT fail while the event INSERT, which comes first, succeeds.
    async with app.state.engine.begin() as connection:
        await connection.execute(
            text(
                "ALTER TABLE deliveries ADD CONSTRAINT ck_test_always_fails CHECK (false) NOT VALID"
            )
        )
    # The failure becomes a 500 instead of being re-raised into the test.
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as unguarded:
            response = await unguarded.post(f"/ingest/{endpoint['token']}", content=b"{}")
    finally:
        async with app.state.engine.begin() as connection:
            await connection.execute(
                text("ALTER TABLE deliveries DROP CONSTRAINT ck_test_always_fails")
            )

    assert response.status_code >= 500
    assert await count_rows(app, "events") == 0
    assert await count_rows(app, "deliveries") == 0


async def test_accepted_body_is_unchanged_and_nothing_is_sent(
    client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint, _ = await setup_route(admin_client)

    with respx.mock(assert_all_called=False) as router:
        response = await client.post(f"/ingest/{endpoint['token']}", content=b"{}")

    assert response.status_code == 202
    body: dict[str, Any] = response.json()
    assert set(body) == {"event_id", "status", "received_at"}
    assert body["status"] == "accepted"
    assert router.calls.call_count == 0
