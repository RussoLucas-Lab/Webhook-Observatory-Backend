from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from httpx import AsyncClient, Response

PROJECTS = "/api/v1/projects"
UNKNOWN = f"{PROJECTS}/6f1c3a7e-0000-4000-8000-000000000000"


async def create(client: AsyncClient, **body: Any) -> dict[str, Any]:
    response = await client.post(PROJECTS, json={"name": "Payments", **body})
    assert response.status_code == 201, response.text
    return response.json()


def assert_problem(response: Response, status: int, field: str | None = None) -> None:
    assert response.status_code == status
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["status"] == status
    if field:
        assert field in [error["loc"][-1] for error in response.json()["errors"]]


async def test_create_with_name_and_description(admin_client: AsyncClient) -> None:
    project = await create(admin_client, description="Stripe webhooks")

    UUID(project["id"])
    assert project["name"] == "Payments"
    assert project["description"] == "Stripe webhooks"
    assert project["created_at"] == project["updated_at"]
    fetched = await admin_client.get(f"{PROJECTS}/{project['id']}")
    assert fetched.status_code == 200
    assert fetched.json() == project


async def test_response_shape_and_utc_timestamps(admin_client: AsyncClient) -> None:
    project = await create(admin_client)

    body = (await admin_client.get(f"{PROJECTS}/{project['id']}")).json()

    assert set(body) == {"id", "name", "description", "created_at", "updated_at"}
    for field in ("created_at", "updated_at"):
        assert datetime.fromisoformat(body[field]).utcoffset() == timedelta(0)


async def test_create_with_name_only(admin_client: AsyncClient) -> None:
    assert (await create(admin_client))["description"] is None


async def test_duplicate_names_are_allowed(admin_client: AsyncClient) -> None:
    assert (await create(admin_client))["id"] != (await create(admin_client))["id"]


async def test_name_of_maximum_length(admin_client: AsyncClient) -> None:
    await create(admin_client, name="n" * 120)


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({"description": "x"}, "name"),
        ({"name": ""}, "name"),
        ({"name": "n" * 121}, "name"),
        ({"name": None}, "name"),
        ({"name": "Payments", "id": "6f1c3a7e-0000-4000-8000-000000000000"}, "id"),
    ],
)
async def test_invalid_create_is_rejected(
    admin_client: AsyncClient, body: dict[str, Any], field: str
) -> None:
    assert_problem(await admin_client.post(PROJECTS, json=body), 422, field)

    assert (await admin_client.get(PROJECTS)).json()["items"] == []


async def test_get_unknown_project(admin_client: AsyncClient) -> None:
    assert_problem(await admin_client.get(UNKNOWN), 404)


async def test_get_malformed_id(admin_client: AsyncClient) -> None:
    assert_problem(await admin_client.get(f"{PROJECTS}/not-a-uuid"), 422, "project_id")


async def test_rename_bumps_updated_at_only(admin_client: AsyncClient) -> None:
    before = await create(admin_client, description="Stripe webhooks")
    url = f"{PROJECTS}/{before['id']}"

    response = await admin_client.patch(url, json={"name": "Billing"})

    assert response.status_code == 200
    after = response.json()
    assert after["name"] == "Billing"
    assert after["description"] == "Stripe webhooks"
    assert after["created_at"] == before["created_at"]
    assert datetime.fromisoformat(after["updated_at"]) > datetime.fromisoformat(
        before["updated_at"]
    )
    assert (await admin_client.get(url)).json() == after


async def test_null_clears_the_description(admin_client: AsyncClient) -> None:
    before = await create(admin_client, description="Stripe webhooks")

    response = await admin_client.patch(f"{PROJECTS}/{before['id']}", json={"description": None})

    assert response.status_code == 200
    assert response.json()["description"] is None
    assert response.json()["name"] == before["name"]


@pytest.mark.parametrize("body", [{}, {"name": "Payments"}])
async def test_patch_without_changes_is_a_no_op(
    admin_client: AsyncClient, body: dict[str, Any]
) -> None:
    before = await create(admin_client)

    response = await admin_client.patch(f"{PROJECTS}/{before['id']}", json=body)

    assert response.status_code == 200
    assert response.json() == before


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({"name": None}, "name"),
        ({"name": ""}, "name"),
        ({"name": "n" * 121}, "name"),
        ({"created_at": "2020-01-01T00:00:00Z"}, "created_at"),
    ],
)
async def test_invalid_patch_changes_nothing(
    admin_client: AsyncClient, body: dict[str, Any], field: str
) -> None:
    before = await create(admin_client)
    url = f"{PROJECTS}/{before['id']}"

    assert_problem(await admin_client.patch(url, json=body), 422, field)

    assert (await admin_client.get(url)).json() == before


async def test_patch_unknown_project(admin_client: AsyncClient) -> None:
    assert_problem(await admin_client.patch(UNKNOWN, json={"name": "X"}), 404)


async def test_patch_malformed_id(admin_client: AsyncClient) -> None:
    response = await admin_client.patch(f"{PROJECTS}/not-a-uuid", json={"name": "X"})

    assert_problem(response, 422, "project_id")
