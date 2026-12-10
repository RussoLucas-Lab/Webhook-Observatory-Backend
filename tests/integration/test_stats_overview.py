"""`GET /api/v1/stats/overview` (spec `delivery-stats`)."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from httpx import AsyncClient

from app.config import Settings
from app.worker.claim import claim_in_transaction
from app.worker.retention import sweep
from tests.integration.delivery_helpers import (
    API,
    UNKNOWN_ID,
    create_destination,
    execute,
    finish_delivery,
    ingest,
    link,
    setup_route,
)
from tests.integration.retention_helpers import route, seed
from tests.integration.stats_helpers import (
    DAY,
    at,
    attempt,
    counts,
    delivery,
    event,
    get,
    window,
)

pytestmark = pytest.mark.usefixtures("fake_dns")

WHOLE_DAY = window(DAY, DAY + timedelta(days=1))


async def overview(admin: AsyncClient, **params: str) -> dict:
    return await get(admin, "overview", **(WHOLE_DAY | params))


async def test_counts_match_the_stored_rows(app: FastAPI, admin_client: AsyncClient) -> None:
    endpoint, destination = await route(admin_client)
    events = [await event(app, endpoint, at(10)) for _ in range(3)]
    statuses = ["succeeded"] * 3 + ["dead_letter", "retry_scheduled", "cancelled"]
    for status in statuses:
        await delivery(app, events[0], destination, at(10), status)
    outside = await event(app, endpoint, at(10, day=14))
    await delivery(app, outside, destination, at(10, day=14))

    body = await overview(admin_client)

    assert set(body) == {"from", "to", "events_received", "deliveries", "attempts"}
    assert (body["from"], body["to"]) == ("2026-01-15T00:00:00Z", "2026-01-16T00:00:00Z")
    assert body["events_received"] == 3
    assert body["deliveries"] == {
        "total": 6,
        "by_status": counts(succeeded=3, dead_letter=1, retry_scheduled=1, cancelled=1),
        "success_rate": 0.75,
    }


async def test_no_terminal_delivery_gives_no_success_rate(
    app: FastAPI, admin_client: AsyncClient
) -> None:
    endpoint, destination = await route(admin_client)
    event_id = await event(app, endpoint, at(10))
    await delivery(app, event_id, destination, at(10), "pending")

    deliveries = (await overview(admin_client))["deliveries"]

    assert deliveries["success_rate"] is None
    assert deliveries["by_status"] == counts(pending=1)


async def test_empty_window(admin_client: AsyncClient) -> None:
    body = await overview(admin_client)

    assert body["events_received"] == 0
    assert body["deliveries"] == {"total": 0, "by_status": counts(), "success_rate": None}
    assert body["attempts"] == {
        "total": 0,
        "retries": 0,
        "latency_ms": {"avg": None, "p95": None, "sample_count": 0},
    }


async def test_attempts_retries_and_latency(app: FastAPI, admin_client: AsyncClient) -> None:
    endpoint, destination = await route(admin_client)
    event_id = await event(app, endpoint, at(10))
    first = await delivery(app, event_id, destination, at(10))
    await attempt(app, first, 1, at(10), 100, "retryable_error")
    await attempt(app, first, 2, at(11), 300, "retryable_error")
    await attempt(app, first, 3, at(12), 200)
    second = await delivery(app, event_id, destination, at(10), "dead_letter")
    await attempt(app, second, 1, at(10), None, "permanent_error")

    attempts = (await overview(admin_client))["attempts"]

    assert attempts == {
        "total": 4,
        "retries": 2,
        "latency_ms": {"avg": 200.0, "p95": 290.0, "sample_count": 3},
    }


async def test_deliveries_anchor_at_creation_and_attempts_at_start(
    app: FastAPI, admin_client: AsyncClient
) -> None:
    endpoint, destination = await route(admin_client)
    event_id = await event(app, endpoint, at(9, 50))
    delivery_id = await delivery(app, event_id, destination, at(9, 50))
    await attempt(app, delivery_id, 1, at(10, 5), 10)

    body = await get(admin_client, "overview", **window(at(10), at(11)))

    assert body["deliveries"]["total"] == 0
    assert body["attempts"]["total"] == 1


async def test_window_bounds_are_half_open(app: FastAPI, admin_client: AsyncClient) -> None:
    endpoint, _ = await route(admin_client)
    for hour in (10, 11, 12):
        await event(app, endpoint, at(hour))

    body = await get(admin_client, "overview", **window(at(10), at(12)))

    assert body["events_received"] == 2


async def test_status_is_read_at_request_time(app: FastAPI, admin_client: AsyncClient) -> None:
    endpoint, destination = await route(admin_client)
    event_id = await event(app, endpoint, at(10))
    delivery_id = await delivery(app, event_id, destination, at(10), "retry_scheduled")

    before = await overview(admin_client)
    await finish_delivery(app, delivery_id, "succeeded")
    after = await overview(admin_client)

    assert before["deliveries"]["by_status"] == counts(retry_scheduled=1)
    assert after["deliveries"]["by_status"] == counts(succeeded=1)


async def test_a_replay_is_a_delivery_of_its_own(app: FastAPI, admin_client: AsyncClient) -> None:
    endpoint, destination = await route(admin_client)
    event_id = await event(app, endpoint, at(10))
    await delivery(app, event_id, destination, at(10), "dead_letter")
    await delivery(app, event_id, destination, at(11), "succeeded")

    deliveries = (await overview(admin_client))["deliveries"]

    assert deliveries["total"] == 2
    assert deliveries["success_rate"] == 0.5


async def test_filters(app: FastAPI, admin_client: AsyncClient) -> None:
    endpoint, [d1, d2] = await setup_route(admin_client, destinations=2)
    other_endpoint, d3 = await route(admin_client)
    e1, one, two = endpoint["id"], d1["id"], d2["id"]
    # D1 also receives from the second endpoint, so the combined filter has work to do.
    a = await event(app, e1, at(10))
    b = await event(app, e1, at(10))
    await event(app, e1, at(10))  # no delivery
    c = await event(app, other_endpoint, at(10))
    for event_id, destination in ((a, one), (a, two), (b, two), (c, one), (c, d3)):
        delivery_id = await delivery(app, event_id, destination, at(10))
        await attempt(app, delivery_id, 1, at(10), 50)

    async def totals(**params: str) -> tuple[int, int, int]:
        body = await overview(admin_client, **params)
        return (
            body["events_received"],
            body["deliveries"]["total"],
            body["attempts"]["total"],
        )

    assert await totals() == (4, 5, 5)
    assert await totals(endpoint_id=e1) == (3, 3, 3)
    assert await totals(destination_id=one) == (2, 2, 2)
    assert await totals(destination_id=two) == (2, 2, 2)
    assert await totals(endpoint_id=e1, destination_id=one) == (1, 1, 1)
    assert await totals(endpoint_id=UNKNOWN_ID) == (0, 0, 0)
    assert await totals(destination_id=UNKNOWN_ID) == (0, 0, 0)


@pytest.mark.parametrize("parameter", ["endpoint_id", "destination_id"])
async def test_malformed_filter(admin_client: AsyncClient, parameter: str) -> None:
    response = await admin_client.get(f"{API}/stats/overview", params={parameter: "not-a-uuid"})

    assert response.status_code == 422
    assert response.json()["errors"][0]["loc"][-1] == parameter


async def test_default_window(app: FastAPI, admin_client: AsyncClient) -> None:
    endpoint, _ = await route(admin_client)
    now = datetime.now(UTC)
    await event(app, endpoint, now - timedelta(hours=2))
    await event(app, endpoint, now - timedelta(hours=30))

    body = await get(admin_client, "overview")

    assert body["events_received"] == 1
    start, end = datetime.fromisoformat(body["from"]), datetime.fromisoformat(body["to"])
    assert end - start == timedelta(hours=24)
    assert now <= end <= datetime.now(UTC)


async def test_offsets_are_echoed_in_utc(admin_client: AsyncClient) -> None:
    body = await get(
        admin_client,
        "overview",
        **{"from": "2026-01-15T12:00:00+02:00", "to": "2026-01-15T14:00:00+02:00"},
    )

    assert (body["from"], body["to"]) == ("2026-01-15T10:00:00Z", "2026-01-15T12:00:00Z")


@pytest.mark.parametrize(
    ("params", "parameter"),
    [
        ({"from": "yesterday"}, "from"),
        ({"to": "2026-01-15T12:00:00"}, "to"),
        ({"from": "1768471200"}, "from"),
        ({"from": "2026-01-15T12:00:00Z", "to": "2026-01-15T10:00:00Z"}, "to"),
        ({"from": "2026-01-15T12:00:00Z", "to": "2026-01-15T12:00:00Z"}, "to"),
        ({"from": "2025-01-01T00:00:00Z", "to": "2026-01-03T00:00:00Z"}, "from"),
        ({"to": "0001-01-01T00:00:00Z"}, "to"),
    ],
)
async def test_invalid_window(
    admin_client: AsyncClient, params: dict[str, str], parameter: str
) -> None:
    response = await admin_client.get(f"{API}/stats/overview", params=params)

    assert response.status_code == 422
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["errors"][0]["loc"] == ["query", parameter]
    assert not any(value in response.text for value in params.values())


async def test_the_longest_window_is_accepted(admin_client: AsyncClient) -> None:
    await get(
        admin_client,
        "overview",
        **{"from": "2025-01-01T00:00:00Z", "to": "2026-01-02T00:00:00Z"},
    )


async def test_retention_decides_what_is_counted(
    app: FastAPI, admin_client: AsyncClient, settings: Settings
) -> None:
    endpoint, destination = await route(admin_client)
    await seed(app, endpoint, "10 days", destination_id=destination, deliveries=("succeeded",))
    await seed(
        app, endpoint, "10 days", destination_id=destination, deliveries=("retry_scheduled",)
    )
    # `seed` dates the events 10 days ago but the deliveries and attempts now.
    await execute(app, "UPDATE deliveries SET created_at = now() - interval '10 days'")
    now = datetime.now(UTC)
    ten_days_ago = window(now - timedelta(days=11), now - timedelta(days=9))

    await sweep(app.state.sessionmaker, settings, asyncio.Event())
    body = await get(admin_client, "overview", **ten_days_ago)

    assert body["events_received"] == 1
    assert body["deliveries"]["by_status"] == counts(retry_scheduled=1)


async def test_without_a_key(client: AsyncClient) -> None:
    for name in ("overview", "timeseries"):
        response = await client.get(f"{API}/stats/{name}")

        assert response.status_code == 401
        assert response.headers["content-type"] == "application/problem+json"
        assert "events_received" not in response.text


async def test_nothing_sensitive_in_the_body(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint, _ = await setup_route(admin_client)
    destination = await create_destination(
        admin_client,
        (await admin_client.get(f"{API}/projects")).json()["items"][0]["id"],
        name="Marked",
        url="https://hooks.example.com/path?key=url-marker-777",
    )
    await link(admin_client, endpoint, destination)
    event_id = await ingest(client, endpoint, b"payload-marker-555")
    [first, *_] = (await admin_client.get(f"{API}/events/{event_id}")).json()["deliveries"]

    for name in ("overview", "timeseries"):
        response = await admin_client.get(f"{API}/stats/{name}")

        assert response.status_code == 200
        for secret in (
            endpoint["token"],
            "url-marker-777",
            "hooks.example.com",
            "payload-marker-555",
            event_id,
            first["id"],
        ):
            assert secret not in response.text


async def test_a_claim_in_progress_does_not_block_statistics(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint, _ = await setup_route(admin_client)
    await ingest(client, endpoint)

    async with app.state.sessionmaker() as session:
        batch = await claim_in_transaction(session, 10, 60)  # locks held, not committed
        assert len(batch.jobs) == 1
        async with asyncio.timeout(1):
            body = await get(admin_client, "overview")
        await session.commit()

    assert body["deliveries"]["by_status"] == counts(pending=1)
