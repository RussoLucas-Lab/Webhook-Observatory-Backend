"""The read API for deliveries and their attempts."""

from typing import Any
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import text

from tests.integration.delivery_helpers import (
    API,
    UNKNOWN_ID,
    attempts_of,
    create_destination,
    create_endpoint,
    create_project,
    deliveries_of,
    fetch,
    finish_delivery,
    ingest,
    link,
    setup_route,
)
from tests.integration.destination_helpers import SECRET, auth, walk

pytestmark = pytest.mark.usefixtures("fake_dns")

DELIVERIES = f"{API}/deliveries"
DELIVERY_KEYS = {
    "id",
    "event_id",
    "destination_id",
    "status",
    "attempt_count",
    "max_attempts",
    "next_attempt_at",
    "lease_expires_at",
    "last_error_code",
    "dead_letter_reason",
    "is_replay",
    "created_at",
    "updated_at",
    "completed_at",
}
ATTEMPT_KEYS = {
    "id",
    "delivery_id",
    "attempt_number",
    "outcome",
    "http_status",
    "error_code",
    "error_message",
    "response_excerpt",
    "started_at",
    "finished_at",
    "duration_ms",
}


def assert_problem(response: Response, status: int, loc: list[str] | None = None) -> None:
    assert response.status_code == status, response.text
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["status"] == status
    if loc is not None:
        assert loc in [error["loc"] for error in response.json()["errors"]]


async def ids(admin: AsyncClient, **params: Any) -> list[str]:
    response = await admin.get(DELIVERIES, params=params)
    assert response.status_code == 200, response.text
    return [item["id"] for item in response.json()["items"]]


async def insert_attempt(app: FastAPI, delivery_id: str) -> None:
    """A finished, successful first attempt."""
    await fetch_none(
        app,
        "INSERT INTO delivery_attempts (id, delivery_id, attempt_number, outcome, http_status, "
        "response_excerpt, started_at, finished_at, duration_ms) VALUES (gen_random_uuid(), "
        ":id, 1, 'success', 200, 'ok', now(), now(), 12)",
        id=UUID(delivery_id),
    )


async def fetch_none(app: FastAPI, sql: str, **params: Any) -> None:
    async with app.state.engine.begin() as connection:
        await connection.execute(text(sql), params)


# Representation


async def test_new_delivery_shape(
    client: AsyncClient, admin_client: AsyncClient, app: FastAPI
) -> None:
    endpoint, [destination] = await setup_route(admin_client, max_attempts=3)
    event_id = await ingest(client, endpoint)
    [row] = await deliveries_of(app, event_id)

    response = await admin_client.get(f"{DELIVERIES}/{row['id']}")

    assert response.status_code == 200
    delivery = response.json()
    assert set(delivery) == DELIVERY_KEYS
    assert delivery["event_id"] == event_id
    assert delivery["destination_id"] == destination["id"]
    assert delivery["status"] == "pending"
    assert delivery["attempt_count"] == 0
    assert delivery["max_attempts"] == 3
    assert delivery["is_replay"] is False
    for member in ("lease_expires_at", "last_error_code", "dead_letter_reason", "completed_at"):
        assert delivery[member] is None


async def test_unknown_and_malformed_ids(admin_client: AsyncClient) -> None:
    for suffix in ("", "/attempts"):
        assert_problem(await admin_client.get(f"{DELIVERIES}/{UNKNOWN_ID}{suffix}"), 404)
        assert_problem(
            await admin_client.get(f"{DELIVERIES}/not-a-uuid{suffix}"), 422, ["path", "delivery_id"]
        )


# Listing


async def test_filter_by_event(
    client: AsyncClient, admin_client: AsyncClient, app: FastAPI
) -> None:
    endpoint, _ = await setup_route(admin_client, destinations=2)
    first = await ingest(client, endpoint)
    second = await ingest(client, endpoint)

    listed = await ids(admin_client, event_id=first)

    assert sorted(listed) == sorted(str(row["id"]) for row in await deliveries_of(app, first))
    assert len(listed) == 2
    assert not set(listed) & {str(row["id"]) for row in await deliveries_of(app, second)}


async def test_filter_by_destination_and_status(
    client: AsyncClient, admin_client: AsyncClient, app: FastAPI
) -> None:
    endpoint, [d1, d2] = await setup_route(admin_client, destinations=2)
    e1 = await ingest(client, endpoint)
    # The second event only goes to d1.
    await admin_client.delete(f"{API}/endpoints/{endpoint['id']}/destinations/{d2['id']}")
    e2 = await ingest(client, endpoint)
    by_pair = {
        (str(row["event_id"]), str(row["destination_id"])): str(row["id"])
        for event_id in (e1, e2)
        for row in await deliveries_of(app, event_id)
    }
    await finish_delivery(app, by_pair[(e1, d1["id"])], "succeeded")
    await finish_delivery(app, by_pair[(e1, d2["id"])], "succeeded")
    await finish_delivery(app, by_pair[(e2, d1["id"])], "dead_letter")

    assert await ids(admin_client, destination_id=d1["id"], status="succeeded") == [
        by_pair[(e1, d1["id"])]
    ]
    assert await ids(admin_client, destination_id=d1["id"], status="dead_letter") == [
        by_pair[(e2, d1["id"])]
    ]
    assert await ids(admin_client, status="pending") == []


async def test_newest_first_and_pagination(
    client: AsyncClient, admin_client: AsyncClient, app: FastAPI
) -> None:
    endpoint, _ = await setup_route(admin_client, destinations=5)
    await ingest(client, endpoint)  # five deliveries sharing one `created_at`

    pages = await walk(admin_client, DELIVERIES, limit=2)

    assert [len(page) for page in pages] == [2, 2, 1]
    flat = [delivery_id for page in pages for delivery_id in page]
    assert len(set(flat)) == 5
    ordered = await fetch(app, "SELECT id FROM deliveries ORDER BY created_at DESC, id DESC")
    assert flat == [str(row["id"]) for row in ordered]


async def test_unknown_filter_target_is_empty(admin_client: AsyncClient) -> None:
    for name in ("event_id", "destination_id"):
        assert await ids(admin_client, **{name: UNKNOWN_ID}) == []


@pytest.mark.parametrize(
    ("name", "value"),
    [("status", "done"), ("event_id", "not-a-uuid"), ("destination_id", "not-a-uuid")],
)
async def test_invalid_filters(admin_client: AsyncClient, name: str, value: str) -> None:
    response = await admin_client.get(DELIVERIES, params={name: value})

    assert_problem(response, 422, ["query", name])


# Attempts


async def test_attempts_shape(client: AsyncClient, admin_client: AsyncClient, app: FastAPI) -> None:
    endpoint, _ = await setup_route(admin_client)
    [row] = await deliveries_of(app, await ingest(client, endpoint))
    await insert_attempt(app, str(row["id"]))

    response = await admin_client.get(f"{DELIVERIES}/{row['id']}/attempts")

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"items"}
    [attempt] = body["items"]
    assert set(attempt) == ATTEMPT_KEYS
    assert attempt["attempt_number"] == 1
    assert attempt["outcome"] == "success"
    assert attempt["http_status"] == 200
    assert attempt["delivery_id"] == str(row["id"])
    assert len(await attempts_of(app, row["id"])) == 1


async def test_pending_delivery_has_no_attempts(
    client: AsyncClient, admin_client: AsyncClient, app: FastAPI
) -> None:
    endpoint, _ = await setup_route(admin_client)
    [row] = await deliveries_of(app, await ingest(client, endpoint))

    response = await admin_client.get(f"{DELIVERIES}/{row['id']}/attempts")

    assert response.status_code == 200
    assert response.json() == {"items": []}


# Secrets and auth


async def test_destination_secrets_are_never_exposed(
    client: AsyncClient, admin_client: AsyncClient, app: FastAPI
) -> None:
    project_id = await create_project(admin_client)
    endpoint = await create_endpoint(admin_client, project_id)
    destination = await create_destination(
        admin_client,
        project_id,
        url="https://hooks.example.com/t/url-token-777",
        auth_header=auth(),
    )
    await link(admin_client, endpoint, destination)
    [row] = await deliveries_of(app, await ingest(client, endpoint))
    await insert_attempt(app, str(row["id"]))

    responses = [
        await admin_client.get(f"{DELIVERIES}/{row['id']}"),
        await admin_client.get(DELIVERIES),
        await admin_client.get(f"{DELIVERIES}/{row['id']}/attempts"),
    ]

    for response in responses:
        assert response.status_code == 200
        assert SECRET not in response.text
        assert "url-token-777" not in response.text


async def test_unauthenticated_requests_get_401(client: AsyncClient) -> None:
    for path in (DELIVERIES, f"{DELIVERIES}/{UNKNOWN_ID}", f"{DELIVERIES}/{UNKNOWN_ID}/attempts"):
        response = await client.get(path)
        assert_problem(response, 401)
        assert response.headers["www-authenticate"] == "Bearer"
