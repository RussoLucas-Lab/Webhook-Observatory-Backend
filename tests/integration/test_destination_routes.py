import asyncio
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import func, select

from app.destinations.models import EndpointDestination
from tests.integration.destination_helpers import (
    API,
    UNKNOWN_ID,
    assert_problem,
    auth,
    create,
    create_project,
    item,
    listed,
    read,
    walk,
)

pytestmark = pytest.mark.usefixtures("fake_dns")


async def create_endpoint(client: AsyncClient, project_id: str) -> dict[str, Any]:
    response = await client.post(f"{API}/projects/{project_id}/endpoints", json={"name": "Stripe"})
    assert response.status_code == 201, response.text
    return response.json()


async def pair(client: AsyncClient, **body: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    """An endpoint and a destination of the same project, not linked."""
    project_id = await create_project(client)
    return await create_endpoint(client, project_id), await create(client, project_id, **body)


def routes(endpoint_id: str) -> str:
    return f"{API}/endpoints/{endpoint_id}/destinations"


def route(endpoint_id: str, destination_id: str) -> str:
    return f"{routes(endpoint_id)}/{destination_id}"


async def link(client: AsyncClient, endpoint: dict[str, Any], destination: dict[str, Any]) -> None:
    response = await client.put(route(endpoint["id"], destination["id"]))
    assert response.status_code == 204, response.text
    assert response.content == b""


async def linked_ids(client: AsyncClient, endpoint: dict[str, Any]) -> list[str]:
    return [entry["id"] for entry in await listed(client, routes(endpoint["id"]))]


async def revoke(client: AsyncClient, endpoint: dict[str, Any]) -> None:
    response = await client.post(f"{API}/endpoints/{endpoint['id']}/revoke")
    assert response.status_code == 200, response.text


async def route_count(app: FastAPI) -> int:
    async with app.state.sessionmaker() as session:
        return await session.scalar(select(func.count()).select_from(EndpointDestination))


# Link


async def test_link(admin_client: AsyncClient) -> None:
    endpoint, destination = await pair(admin_client)

    await link(admin_client, endpoint, destination)

    assert await linked_ids(admin_client, endpoint) == [destination["id"]]


async def test_link_is_idempotent(admin_client: AsyncClient) -> None:
    endpoint, destination = await pair(admin_client)

    await link(admin_client, endpoint, destination)
    await link(admin_client, endpoint, destination)

    assert await linked_ids(admin_client, endpoint) == [destination["id"]]


async def test_concurrent_links_of_the_same_pair(admin_client: AsyncClient, app: FastAPI) -> None:
    endpoint, destination = await pair(admin_client)
    url = route(endpoint["id"], destination["id"])

    responses = await asyncio.gather(admin_client.put(url), admin_client.put(url))

    assert [response.status_code for response in responses] == [204, 204]
    assert await route_count(app) == 1


async def test_cross_project_link_is_rejected(admin_client: AsyncClient, app: FastAPI) -> None:
    endpoint, _ = await pair(admin_client)
    foreign = await create(admin_client)

    assert_problem(await admin_client.put(route(endpoint["id"], foreign["id"])), 422)
    assert await route_count(app) == 0


async def test_link_unknown_ids(admin_client: AsyncClient) -> None:
    endpoint, destination = await pair(admin_client)

    assert_problem(await admin_client.put(route(endpoint["id"], UNKNOWN_ID)), 404)
    assert_problem(await admin_client.put(route(UNKNOWN_ID, destination["id"])), 404)


async def test_link_malformed_ids(admin_client: AsyncClient) -> None:
    endpoint, destination = await pair(admin_client)

    assert_problem(
        await admin_client.put(route("not-a-uuid", destination["id"])), 422, "endpoint_id"
    )
    assert_problem(
        await admin_client.put(route(endpoint["id"], "not-a-uuid")), 422, "destination_id"
    )


async def test_revoked_endpoint_cannot_be_linked(admin_client: AsyncClient, app: FastAPI) -> None:
    endpoint, destination = await pair(admin_client)
    await revoke(admin_client, endpoint)

    assert_problem(await admin_client.put(route(endpoint["id"], destination["id"])), 409)
    assert await route_count(app) == 0


async def test_disabled_ends_can_be_linked(admin_client: AsyncClient) -> None:
    endpoint, destination = await pair(admin_client)
    await admin_client.patch(f"{API}/endpoints/{endpoint['id']}", json={"status": "disabled"})
    await admin_client.patch(item(destination), json={"status": "disabled"})

    await link(admin_client, endpoint, destination)


# Unlink


async def test_unlink(admin_client: AsyncClient) -> None:
    endpoint, destination = await pair(admin_client)
    await link(admin_client, endpoint, destination)

    response = await admin_client.delete(route(endpoint["id"], destination["id"]))

    assert response.status_code == 204
    assert response.content == b""
    assert await linked_ids(admin_client, endpoint) == []
    assert await read(admin_client, destination) == destination


async def test_unlink_is_idempotent(admin_client: AsyncClient) -> None:
    endpoint, destination = await pair(admin_client)
    foreign = await create(admin_client)

    for other in (destination, foreign):
        response = await admin_client.delete(route(endpoint["id"], other["id"]))
        assert response.status_code == 204


async def test_unlink_keeps_events(admin_client: AsyncClient, client: AsyncClient) -> None:
    endpoint, destination = await pair(admin_client)
    await link(admin_client, endpoint, destination)
    accepted = await client.post(f"/ingest/{endpoint['token']}", json={"n": 1})
    assert accepted.is_success, accepted.text
    events = f"{API}/events?endpoint_id={endpoint['id']}"
    before = await listed(admin_client, events)

    await admin_client.delete(route(endpoint["id"], destination["id"]))

    assert len(before) == 1
    assert await listed(admin_client, events) == before


async def test_unlink_unknown_and_malformed(admin_client: AsyncClient) -> None:
    endpoint, destination = await pair(admin_client)

    assert_problem(await admin_client.delete(route(UNKNOWN_ID, destination["id"])), 404)
    assert_problem(await admin_client.delete(route(endpoint["id"], UNKNOWN_ID)), 404)
    assert_problem(await admin_client.delete(route(endpoint["id"], "not-a-uuid")), 422)


async def test_revoked_endpoint_routes_are_frozen(admin_client: AsyncClient) -> None:
    endpoint, destination = await pair(admin_client)
    await link(admin_client, endpoint, destination)
    await revoke(admin_client, endpoint)

    assert_problem(await admin_client.delete(route(endpoint["id"], destination["id"])), 409)
    assert await linked_ids(admin_client, endpoint) == [destination["id"]]


# List linked


async def test_list_most_recent_link_first(admin_client: AsyncClient) -> None:
    project_id = await create_project(admin_client)
    endpoint = await create_endpoint(admin_client, project_id)
    a, b, _unlinked = [await create(admin_client, project_id, name=name) for name in "ABC"]
    await link(admin_client, endpoint, b)
    await link(admin_client, endpoint, a)

    response = await admin_client.get(routes(endpoint["id"]))

    body = response.json()
    assert [entry["name"] for entry in body["items"]] == ["A", "B"]
    assert body["next_cursor"] is None


async def test_list_hides_the_auth_value(admin_client: AsyncClient) -> None:
    endpoint, destination = await pair(admin_client, auth_header=auth())
    await link(admin_client, endpoint, destination)

    response = await admin_client.get(routes(endpoint["id"]))

    assert response.json()["items"] == [destination]
    assert destination["has_auth_header"] is True
    assert "s3cr3t-value" not in response.text


async def test_list_without_links(admin_client: AsyncClient) -> None:
    endpoint, _ = await pair(admin_client)

    response = await admin_client.get(routes(endpoint["id"]))

    assert response.status_code == 200
    assert response.json() == {"items": [], "next_cursor": None}


async def test_list_walks_pages(admin_client: AsyncClient) -> None:
    project_id = await create_project(admin_client)
    endpoint = await create_endpoint(admin_client, project_id)
    destinations = [await create(admin_client, project_id) for _ in range(5)]
    # Linked in the opposite order of creation: the cursor must follow the link, not the row.
    for destination in reversed(destinations):
        await link(admin_client, endpoint, destination)

    pages = await walk(admin_client, routes(endpoint["id"]), limit=2)

    assert [len(page) for page in pages] == [2, 2, 1]
    assert [id_ for page in pages for id_ in page] == [d["id"] for d in destinations]


async def test_revoked_endpoint_is_listable(admin_client: AsyncClient) -> None:
    endpoint, destination = await pair(admin_client)
    await link(admin_client, endpoint, destination)
    await revoke(admin_client, endpoint)

    assert await linked_ids(admin_client, endpoint) == [destination["id"]]


async def test_list_unknown_endpoint(admin_client: AsyncClient) -> None:
    assert_problem(await admin_client.get(routes(UNKNOWN_ID)), 404)
    assert_problem(await admin_client.get(routes("not-a-uuid")), 422, "endpoint_id")


# Authentication


async def test_unauthenticated_link_has_no_effect(
    admin_client: AsyncClient, client: AsyncClient
) -> None:
    endpoint, destination = await pair(admin_client)

    response = await client.put(
        route(endpoint["id"], destination["id"]), headers={"Authorization": "Bearer wrong"}
    )

    assert response.status_code == 401
    assert await linked_ids(admin_client, endpoint) == []


async def test_unauthenticated_unlink_has_no_effect(
    admin_client: AsyncClient, client: AsyncClient
) -> None:
    endpoint, destination = await pair(admin_client)
    await link(admin_client, endpoint, destination)

    response = await client.delete(route(endpoint["id"], destination["id"]))

    assert response.status_code == 401
    assert await linked_ids(admin_client, endpoint) == [destination["id"]]
