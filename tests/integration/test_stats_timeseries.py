"""`GET /api/v1/stats/timeseries` (spec `delivery-stats`)."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import event as sqlalchemy_event

from tests.integration.delivery_helpers import API
from tests.integration.retention_helpers import route
from tests.integration.stats_helpers import at, counts, delivery, event, get, window

pytestmark = pytest.mark.usefixtures("fake_dns")


def column(body: dict[str, Any], name: str) -> list[Any]:
    return [bucket[name] for bucket in body["buckets"]]


async def test_hourly_buckets_are_zero_filled(app: FastAPI, admin_client: AsyncClient) -> None:
    endpoint, destination = await route(admin_client)
    first = await event(app, endpoint, at(10, 15))
    await event(app, endpoint, at(10, 45))
    await event(app, endpoint, at(12, 30))
    await delivery(app, first, destination, at(10, 15))

    body = await get(admin_client, "timeseries", bucket="hour", **window(at(10), at(13)))

    assert set(body) == {"from", "to", "bucket", "buckets"}
    assert body["bucket"] == "hour"
    assert column(body, "start") == [
        "2026-01-15T10:00:00Z",
        "2026-01-15T11:00:00Z",
        "2026-01-15T12:00:00Z",
    ]
    assert column(body, "events_received") == [2, 0, 1]
    assert body["buckets"][0]["deliveries"] == {"total": 1, "by_status": counts(succeeded=1)}
    assert body["buckets"][1]["deliveries"] == {"total": 0, "by_status": counts()}


async def test_daily_buckets(app: FastAPI, admin_client: AsyncClient) -> None:
    endpoint, destination = await route(admin_client)
    await event(app, endpoint, at(0, day=10))
    await event(app, endpoint, at(23, 59, day=10))
    last = await event(app, endpoint, at(12, day=12))
    await delivery(app, last, destination, at(12, day=12), "dead_letter")

    body = await get(
        admin_client, "timeseries", bucket="day", **window(at(0, day=10), at(0, day=13))
    )

    assert column(body, "start") == [f"2026-01-{day}T00:00:00Z" for day in (10, 11, 12)]
    assert column(body, "events_received") == [2, 0, 1]
    assert body["buckets"][2]["deliveries"]["by_status"] == counts(dead_letter=1)


async def test_partial_buckets_count_only_the_window(
    app: FastAPI, admin_client: AsyncClient
) -> None:
    endpoint, _ = await route(admin_client)
    for hour, minute in ((10, 10), (10, 40), (13, 20)):
        await event(app, endpoint, at(hour, minute))

    body = await get(admin_client, "timeseries", **window(at(10, 30), at(13, 15)))

    assert column(body, "start") == [f"2026-01-15T{h}:00:00Z" for h in (10, 11, 12, 13)]
    assert column(body, "events_received") == [1, 0, 0, 0]


async def test_end_on_a_boundary_adds_no_bucket(admin_client: AsyncClient) -> None:
    body = await get(admin_client, "timeseries", **window(at(10), at(12)))

    assert column(body, "start") == ["2026-01-15T10:00:00Z", "2026-01-15T11:00:00Z"]


async def test_buckets_add_up_to_the_overview_with_filters(
    app: FastAPI, admin_client: AsyncClient
) -> None:
    e1, d1 = await route(admin_client)
    e2, d2 = await route(admin_client)
    statuses = ("pending", "succeeded", "dead_letter", "cancelled", "retry_scheduled")
    for hour, status in enumerate(statuses, start=9):
        for endpoint, destination in ((e1, d1), (e1, d2), (e2, d2)):
            event_id = await event(app, endpoint, at(hour, 30))
            await delivery(app, event_id, destination, at(hour, 30), status)
    span = window(at(10), at(13, 45))

    for filters in ({}, {"endpoint_id": e1}, {"destination_id": d2}):
        series = await get(admin_client, "timeseries", **(span | filters))
        total = await get(admin_client, "overview", **(span | filters))

        assert sum(column(series, "events_received")) == total["events_received"] > 0
        buckets = column(series, "deliveries")
        assert sum(b["total"] for b in buckets) == total["deliveries"]["total"]
        for status, expected in total["deliveries"]["by_status"].items():
            assert sum(b["by_status"][status] for b in buckets) == expected


async def test_filters_apply_per_bucket(app: FastAPI, admin_client: AsyncClient) -> None:
    e1, d1 = await route(admin_client)
    e2, d2 = await route(admin_client)
    for endpoint, destination in ((e1, d1), (e1, d1), (e2, d2)):
        event_id = await event(app, endpoint, at(10, 30))
        await delivery(app, event_id, destination, at(10, 30))
    hour = window(at(10), at(11))

    for filters in ({"endpoint_id": e1}, {"destination_id": d1}):
        body = await get(admin_client, "timeseries", **(hour | filters))

        assert column(body, "events_received") == [2]
        assert body["buckets"][0]["deliveries"]["total"] == 2


async def test_default_bucket_and_window(admin_client: AsyncClient) -> None:
    body = await get(admin_client, "timeseries")

    assert body["bucket"] == "hour"
    on_the_hour = datetime.fromisoformat(body["to"]) == datetime.now(UTC).replace(
        minute=0, second=0, microsecond=0
    )
    assert len(body["buckets"]) == (24 if on_the_hour else 25)


@pytest.mark.parametrize(
    ("params", "parameter"),
    [
        ({"from": "2026-01-15T12:00:00Z", "to": "2026-01-15T10:00:00Z"}, "to"),
        ({"from": "2025-01-01T00:00:00Z", "to": "2026-01-03T00:00:00Z"}, "from"),
        ({"bucket": "week"}, "bucket"),
        ({"from": "2026-01-01T00:00:00Z", "to": "2026-02-01T01:00:00Z"}, "bucket"),
        ({"destination_id": "not-a-uuid"}, "destination_id"),
    ],
)
async def test_invalid_request(
    admin_client: AsyncClient, params: dict[str, str], parameter: str
) -> None:
    response = await admin_client.get(f"{API}/stats/timeseries", params=params)

    assert response.status_code == 422
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["errors"][0]["loc"] == ["query", parameter]


@pytest.mark.parametrize(
    ("end", "bucket", "expected"),
    [("2026-02-01T00:00:00Z", "hour", 744), ("2026-02-01T01:00:00Z", "day", 32)],
)
async def test_large_series(
    admin_client: AsyncClient, end: str, bucket: str, expected: int
) -> None:
    body = await get(
        admin_client,
        "timeseries",
        bucket=bucket,
        **{"from": "2026-01-01T00:00:00Z", "to": end},
    )

    assert len(body["buckets"]) == expected


@contextmanager
def recorded_statements(app: FastAPI) -> Iterator[list[str]]:
    statements: list[str] = []

    def record(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        statements.append(statement)

    engine = app.state.engine.sync_engine
    sqlalchemy_event.listen(engine, "before_cursor_execute", record)
    try:
        yield statements
    finally:
        sqlalchemy_event.remove(engine, "before_cursor_execute", record)


@pytest.mark.parametrize("name", ["overview", "timeseries"])
async def test_each_request_is_one_statement(
    app: FastAPI, admin_client: AsyncClient, name: str
) -> None:
    endpoint, destination = await route(admin_client)
    filters = {"endpoint_id": endpoint, "destination_id": destination}

    with recorded_statements(app) as statements:
        await get(admin_client, name, **filters)

    assert len(statements) == 1
