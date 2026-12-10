"""`delivery_summary` on events, the `delivery_status` filter and the query-count guarantee."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
import respx
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import event

from app.config import Settings
from app.deliveries.models import DeliveryStatus
from app.errors import ValidationProblemDetail
from tests.integration.delivery_helpers import (
    API,
    DESTINATION_URL,
    create_destination,
    create_endpoint,
    create_project,
    deliveries_of,
    execute,
    finish_delivery,
    ingest,
    link,
    setup_route,
)
from tests.integration.worker_helpers import drain

pytestmark = pytest.mark.usefixtures("fake_dns")

EVENTS = f"{API}/events"
STATUSES = [status.value for status in DeliveryStatus]


def counts(**present: int) -> dict[str, int]:
    return dict.fromkeys(STATUSES, 0) | present


def summary(overall_status: str, **present: int) -> dict[str, Any]:
    return {
        "total": sum(present.values()),
        "by_status": counts(**present),
        "overall_status": overall_status,
    }


async def set_status(app: FastAPI, delivery_id: Any, status: str) -> None:
    """Any state, with the columns the table's CHECK constraints tie to it."""
    if status in ("succeeded", "dead_letter", "cancelled"):
        await finish_delivery(app, delivery_id, status)
        return
    lease = "now() + interval '1 minute'" if status == "processing" else "NULL"
    await execute(
        app,
        f"UPDATE deliveries SET status = :status, lease_expires_at = {lease} "  # noqa: S608
        "WHERE id = :id",
        status=status,
        id=delivery_id,
    )


class Route:
    """One endpoint with `size` destinations, to make events with deliveries in chosen states."""

    def __init__(
        self,
        admin: AsyncClient,
        app: FastAPI,
        endpoint: dict[str, Any],
        destinations: list[dict[str, Any]],
    ) -> None:
        self.admin = admin
        self.app = app
        self.endpoint = endpoint
        self.destinations = destinations

    async def event(self, *statuses: str) -> str:
        """Ingest, then set the first deliveries to `statuses`; the rest are deleted."""
        event_id = await ingest(self.admin, self.endpoint)
        rows = await deliveries_of(self.app, event_id)
        for row, status in zip(rows, statuses, strict=False):
            await set_status(self.app, row["id"], status)
        for row in rows[len(statuses) :]:
            await execute(self.app, "DELETE FROM deliveries WHERE id = :id", id=row["id"])
        return event_id


async def make_route(admin: AsyncClient, app: FastAPI, size: int = 3) -> Route:
    endpoint, destinations = await setup_route(admin, destinations=size)
    return Route(admin, app, endpoint, destinations)


async def listed(admin: AsyncClient, **params: Any) -> list[dict[str, Any]]:
    response = await admin.get(EVENTS, params=params)
    assert response.status_code == 200, response.text
    return response.json()["items"]


async def summary_of(admin: AsyncClient, event_id: str) -> dict[str, Any]:
    """The list item's summary, after checking that the detail agrees with it."""
    [item] = [item for item in await listed(admin, limit=200) if item["id"] == event_id]
    detail = (await admin.get(f"{EVENTS}/{event_id}")).json()
    assert detail["delivery_summary"] == item["delivery_summary"]
    by_status = item["delivery_summary"]["by_status"]
    found = [delivery["status"] for delivery in detail["deliveries"]]
    assert {status: found.count(status) for status in STATUSES} == by_status
    return item["delivery_summary"]


# The rule


async def test_no_deliveries(admin_client: AsyncClient) -> None:
    endpoint = await create_endpoint(admin_client, await create_project(admin_client))
    event_id = await ingest(admin_client, endpoint)

    assert await summary_of(admin_client, event_id) == summary("no_deliveries")


@pytest.mark.parametrize(
    ("statuses", "overall"),
    [
        (("dead_letter", "succeeded"), "failed"),
        (("dead_letter", "retry_scheduled"), "failed"),
        (("pending", "succeeded"), "in_progress"),
        (("processing",), "in_progress"),
        (("retry_scheduled", "cancelled"), "in_progress"),
        (("succeeded", "succeeded"), "succeeded"),
        (("succeeded", "cancelled"), "succeeded"),
    ],
)
async def test_overall_status(
    admin_client: AsyncClient, app: FastAPI, statuses: tuple[str, ...], overall: str
) -> None:
    route = await make_route(admin_client, app, size=2)
    event_id = await route.event(*statuses)

    expected = summary(overall, **{status: statuses.count(status) for status in statuses})
    assert await summary_of(admin_client, event_id) == expected


async def test_all_cancelled_through_the_api(admin_client: AsyncClient, app: FastAPI) -> None:
    route = await make_route(admin_client, app, size=2)
    event_id = await ingest(admin_client, route.endpoint)
    for row in await deliveries_of(app, event_id):
        response = await admin_client.post(f"{API}/deliveries/{row['id']}/cancel")
        assert response.status_code == 200, response.text

    assert await summary_of(admin_client, event_id) == summary("cancelled", cancelled=2)


@respx.mock
async def test_delivered_replay_leaves_the_event_failed(
    admin_client: AsyncClient, app: FastAPI, settings: Settings
) -> None:
    respx.post(DESTINATION_URL).respond(200)
    route = await make_route(admin_client, app, size=1)
    event_id = await route.event("dead_letter")
    response = await admin_client.post(
        f"{EVENTS}/{event_id}/replay", json={"destination_id": route.destinations[0]["id"]}
    )
    assert response.status_code == 201, response.text

    await drain(app, settings.model_copy(update={"worker_poll_interval_seconds": 0.05}))

    expected = summary("failed", dead_letter=1, succeeded=1)
    assert await summary_of(admin_client, event_id) == expected


async def test_pending_replay_of_a_never_delivered_event(admin_client: AsyncClient) -> None:
    project_id = await create_project(admin_client)
    endpoint = await create_endpoint(admin_client, project_id)
    event_id = await ingest(admin_client, endpoint)
    destination = await create_destination(admin_client, project_id)
    await link(admin_client, endpoint, destination)
    response = await admin_client.post(
        f"{EVENTS}/{event_id}/replay", json={"destination_id": destination["id"]}
    )
    assert response.status_code == 201, response.text

    assert await summary_of(admin_client, event_id) == summary("in_progress", pending=1)


@respx.mock
async def test_summary_follows_the_worker(
    admin_client: AsyncClient, app: FastAPI, settings: Settings
) -> None:
    respx.post(DESTINATION_URL).respond(200)
    route = await make_route(admin_client, app, size=1)
    event_id = await ingest(admin_client, route.endpoint)
    assert await summary_of(admin_client, event_id) == summary("in_progress", pending=1)

    await drain(app, settings.model_copy(update={"worker_poll_interval_seconds": 0.05}))

    assert await summary_of(admin_client, event_id) == summary("succeeded", succeeded=1)


async def test_summary_exposes_no_delivery_details(admin_client: AsyncClient, app: FastAPI) -> None:
    header_value = "destination-secret-value"
    endpoint, _ = await setup_route(
        admin_client, auth_header={"name": "X-Key", "value": header_value}
    )
    route = Route(admin_client, app, endpoint, [])
    await route.event("dead_letter")

    response = await admin_client.get(EVENTS)

    [item] = response.json()["items"]
    assert set(item["delivery_summary"]) == {"total", "by_status", "overall_status"}
    assert DESTINATION_URL not in response.text
    assert header_value not in response.text


# The filter


async def test_each_filter_value(admin_client: AsyncClient, app: FastAPI) -> None:
    route = await make_route(admin_client, app, size=2)
    events = {
        "failed": await route.event("dead_letter", "succeeded"),
        "succeeded": await route.event("succeeded"),
        "in_progress": await route.event("pending"),
        "no_deliveries": await route.event(),
        "cancelled": await route.event("cancelled"),
    }

    for value, event_id in events.items():
        [item] = await listed(admin_client, delivery_status=value)
        assert item["id"] == event_id
        assert item["delivery_summary"]["overall_status"] == value


async def test_filter_combines_with_other_filters(admin_client: AsyncClient, app: FastAPI) -> None:
    first = await make_route(admin_client, app, size=1)
    second = await make_route(admin_client, app, size=1)
    wanted = await first.event("dead_letter")
    await first.event("succeeded")
    await second.event("dead_letter")

    for extra in (
        {"endpoint_id": first.endpoint["id"]},
        {"project_id": first.endpoint["project_id"]},
    ):
        items = await listed(admin_client, delivery_status="failed", **extra)
        assert [item["id"] for item in items] == [wanted]


async def test_filter_combines_with_pagination(admin_client: AsyncClient, app: FastAPI) -> None:
    route = await make_route(admin_client, app, size=1)
    failed: list[str] = []
    for index in range(9):
        if index % 2:
            await route.event("succeeded")
        else:
            failed.append(await route.event("dead_letter"))

    pages: list[list[str]] = []
    params: dict[str, Any] = {"delivery_status": "failed", "limit": 2}
    while True:
        body = (await admin_client.get(EVENTS, params=params)).json()
        pages.append([item["id"] for item in body["items"]])
        if body["next_cursor"] is None:
            break
        params["cursor"] = body["next_cursor"]

    assert [len(page) for page in pages] == [2, 2, 1]
    assert [event_id for page in pages for event_id in page] == failed[::-1]


async def test_filter_without_a_match(admin_client: AsyncClient, app: FastAPI) -> None:
    await (await make_route(admin_client, app, size=1)).event("succeeded")

    response = await admin_client.get(EVENTS, params={"delivery_status": "cancelled"})

    assert response.status_code == 200
    assert response.json() == {"items": [], "next_cursor": None}


@pytest.mark.parametrize("value", ["dead_letter", "FAILED", ""])
async def test_invalid_filter_value(admin_client: AsyncClient, value: str) -> None:
    response = await admin_client.get(EVENTS, params={"delivery_status": value})

    assert response.status_code == 422
    assert response.headers["content-type"] == "application/problem+json"
    problem = ValidationProblemDetail.model_validate(response.json())
    assert [error.loc[-1] for error in problem.errors] == ["delivery_status"]


async def test_unauthenticated_filtered_list(
    admin_client: AsyncClient, client: AsyncClient, app: FastAPI
) -> None:
    event_id = await (await make_route(admin_client, app, size=1)).event("dead_letter")

    response = await client.get(EVENTS, params={"delivery_status": "failed"})

    assert response.status_code == 401
    assert event_id not in response.text


# Query count


@contextmanager
def counted_statements(app: FastAPI) -> Iterator[list[str]]:
    statements: list[str] = []

    def record(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        statements.append(statement)

    engine = app.state.engine.sync_engine
    event.listen(engine, "before_cursor_execute", record)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", record)


async def test_query_count_does_not_depend_on_page_size(
    admin_client: AsyncClient, app: FastAPI
) -> None:
    route = await make_route(admin_client, app, size=3)
    for _ in range(60):
        event_id = await ingest(admin_client, route.endpoint)
    await execute(
        app,
        "UPDATE deliveries SET status = 'succeeded', completed_at = now() "
        "WHERE destination_id = :id",
        id=route.destinations[0]["id"],
    )

    for extra in ({}, {"delivery_status": "in_progress"}):
        for limit in (5, 50):
            with counted_statements(app) as statements:
                assert len(await listed(admin_client, limit=limit, **extra)) == limit
            assert len(statements) == 1, statements

    # The event with its summary, then its deliveries.
    with counted_statements(app) as statements:
        assert (await admin_client.get(f"{EVENTS}/{event_id}")).status_code == 200
    assert len(statements) == 2, statements
