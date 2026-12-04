import base64
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient

from app.projects.models import Project

PROJECTS = "/api/v1/projects"


async def seed(app: FastAPI, count: int) -> list[str]:
    """Insert in ONE transaction: every row gets the same `created_at`. Returns the ids."""
    async with app.state.sessionmaker() as session:
        projects = [Project(name=f"p{n}") for n in range(count)]
        session.add_all(projects)
        await session.commit()
        return [str(project.id) for project in projects]


async def create(client: AsyncClient, name: str) -> str:
    """A separate request, hence a separate transaction and a later `created_at`."""
    response = await client.post(PROJECTS, json={"name": name})
    assert response.status_code == 201
    return response.json()["id"]


async def get_page(client: AsyncClient, **params: Any) -> dict[str, Any]:
    response = await client.get(PROJECTS, params=params)
    assert response.status_code == 200, response.text
    return response.json()


async def walk(client: AsyncClient, limit: int) -> list[list[str]]:
    pages: list[list[str]] = []
    params: dict[str, Any] = {"limit": limit}
    # Bounded: a broken cursor must fail the test, not hang it.
    for _ in range(20):
        page = await get_page(client, **params)
        pages.append([item["id"] for item in page["items"]])
        if page["next_cursor"] is None:
            return pages
        params["cursor"] = page["next_cursor"]
    pytest.fail("pagination did not end")


async def test_empty_list(admin_client: AsyncClient) -> None:
    assert await get_page(admin_client) == {"items": [], "next_cursor": None}


async def test_newest_first(admin_client: AsyncClient) -> None:
    ids = [await create(admin_client, name) for name in "ABC"]

    page = await get_page(admin_client)

    assert [item["id"] for item in page["items"]] == ids[::-1]
    assert page["next_cursor"] is None


async def test_default_limit(app: FastAPI, admin_client: AsyncClient) -> None:
    await seed(app, 51)

    page = await get_page(admin_client)

    assert len(page["items"]) == 50
    assert page["next_cursor"] is not None


async def test_maximum_limit(app: FastAPI, admin_client: AsyncClient) -> None:
    await seed(app, 201)

    page = await get_page(admin_client, limit=200)

    assert len(page["items"]) == 200
    assert page["next_cursor"] is not None


async def test_exactly_full_last_page_has_no_cursor(
    app: FastAPI, admin_client: AsyncClient
) -> None:
    await seed(app, 3)

    page = await get_page(admin_client, limit=3)

    assert len(page["items"]) == 3
    assert page["next_cursor"] is None


async def test_walking_all_pages(admin_client: AsyncClient) -> None:
    ids = [await create(admin_client, f"p{n}") for n in range(5)]

    pages = await walk(admin_client, limit=2)

    assert [len(page) for page in pages] == [2, 2, 1]
    assert [id_ for page in pages for id_ in page] == ids[::-1]


async def test_equal_created_at_across_pages(app: FastAPI, admin_client: AsyncClient) -> None:
    ids = await seed(app, 5)
    items = (await get_page(admin_client))["items"]
    assert len({item["created_at"] for item in items}) == 1

    pages = await walk(admin_client, limit=2)

    # Canonical UUID strings sort like the bytes PostgreSQL compares.
    assert [id_ for page in pages for id_ in page] == sorted(ids, reverse=True)


async def test_new_items_do_not_shift_later_pages(admin_client: AsyncClient) -> None:
    ids = [await create(admin_client, f"p{n}") for n in range(4)]
    first = await get_page(admin_client, limit=2)

    await create(admin_client, "newer")
    second = await get_page(admin_client, limit=2, cursor=first["next_cursor"])

    assert [item["id"] for item in second["items"]] == [ids[1], ids[0]]
    assert second["next_cursor"] is None


@pytest.mark.parametrize("limit", ["201", "0", "abc"])
async def test_invalid_limit(admin_client: AsyncClient, limit: str) -> None:
    response = await admin_client.get(PROJECTS, params={"limit": limit})

    assert response.status_code == 422
    assert response.headers["content-type"] == "application/problem+json"
    assert [error["loc"][-1] for error in response.json()["errors"]] == ["limit"]


@pytest.mark.parametrize(
    "cursor",
    [
        "not-a-real-cursor-xyz",
        base64.urlsafe_b64encode(b'{"t": 1, "i": 2}').decode().rstrip("="),
    ],
)
async def test_invalid_cursor(admin_client: AsyncClient, cursor: str) -> None:
    response = await admin_client.get(PROJECTS, params={"cursor": cursor})

    assert response.status_code == 422
    assert response.headers["content-type"] == "application/problem+json"
    assert [error["loc"][-1] for error in response.json()["errors"]] == ["cursor"]
    assert cursor not in response.text
