"""Requests shared by the destination and route tests."""

from typing import Any

from httpx import AsyncClient, Response

API = "/api/v1"
UNKNOWN_ID = "6f1c3a7e-0000-4000-8000-000000000000"
URL = "https://hooks.example.com/orders"
SECRET = "Bearer s3cr3t-value"  # noqa: S105  (fake)


async def create_project(client: AsyncClient) -> str:
    response = await client.post(f"{API}/projects", json={"name": "Payments"})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def collection(project_id: str) -> str:
    return f"{API}/projects/{project_id}/destinations"


def item(destination: dict[str, Any]) -> str:
    return f"{API}/destinations/{destination['id']}"


def auth(value: str = SECRET, name: str = "Authorization") -> dict[str, str]:
    return {"name": name, "value": value}


async def create(client: AsyncClient, project_id: str | None = None, **body: Any) -> dict[str, Any]:
    project_id = project_id or await create_project(client)
    body = {"name": "Orders", "url": URL} | body
    response = await client.post(collection(project_id), json=body)
    assert response.status_code == 201, response.text
    return response.json()


async def read(client: AsyncClient, destination: dict[str, Any]) -> dict[str, Any]:
    response = await client.get(item(destination))
    assert response.status_code == 200, response.text
    return response.json()


async def listed(client: AsyncClient, url: str) -> list[dict[str, Any]]:
    response = await client.get(url)
    assert response.status_code == 200, response.text
    return response.json()["items"]


async def walk(client: AsyncClient, url: str, limit: int) -> list[list[str]]:
    """Follow `next_cursor` to the end. Returns the ids of each page."""
    pages: list[list[str]] = []
    cursor: str | None = None
    while True:
        params: dict[str, str | int] = {"limit": limit}
        if cursor:
            params["cursor"] = cursor
        response = await client.get(url, params=params)
        assert response.status_code == 200, response.text
        pages.append([entry["id"] for entry in response.json()["items"]])
        cursor = response.json()["next_cursor"]
        if cursor is None:
            return pages


def assert_problem(response: Response, status: int, field: str | None = None) -> None:
    assert response.status_code == status, response.text
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["status"] == status
    if field:
        assert field in [part for error in response.json()["errors"] for part in error["loc"]]
