"""The request body limit through the real admin API. Scenarios of `request-limits`."""

import json
from collections.abc import AsyncIterator

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import text

from app.config import Settings
from app.main import create_app

URL = "/api/v1/projects"
LIMIT = 65_536
JSON = {"Content-Type": "application/json"}
ALLOWED = "http://localhost:5173"


def project(size: int) -> bytes:
    """A valid project of exactly `size` bytes."""
    empty = json.dumps({"name": "x", "description": ""}).encode()
    return empty[:-2] + b"a" * (size - len(empty)) + empty[-2:]


async def chunks(content: bytes) -> AsyncIterator[bytes]:
    for start in range(0, len(content), 8192):
        yield content[start : start + 8192]


async def count_projects(app: FastAPI) -> int:
    async with app.state.engine.connect() as connection:
        return await connection.scalar(text("SELECT count(*) FROM projects"))


def assert_too_large(response: Response) -> None:
    assert response.status_code == 413, response.text
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["title"] == "Content Too Large"
    assert response.headers["x-request-id"]


async def test_body_of_exactly_the_limit_is_stored(admin_client: AsyncClient) -> None:
    response = await admin_client.post(URL, content=project(LIMIT), headers=JSON)

    assert response.status_code == 201, response.text


async def test_body_over_the_limit_stores_nothing(admin_client: AsyncClient, app: FastAPI) -> None:
    assert_too_large(await admin_client.post(URL, content=project(LIMIT + 1), headers=JSON))
    assert await count_projects(app) == 0


async def test_chunked_body_over_the_limit_stores_nothing(
    admin_client: AsyncClient, app: FastAPI
) -> None:
    response = await admin_client.post(URL, content=chunks(project(2 * LIMIT)), headers=JSON)

    assert_too_large(response)
    assert await count_projects(app) == 0


async def test_oversized_body_without_a_key_is_rejected(client: AsyncClient, app: FastAPI) -> None:
    assert_too_large(await client.post(URL, content=project(LIMIT + 1), headers=JSON))
    assert await count_projects(app) == 0


async def test_small_body_without_a_key_is_still_unauthorized(client: AsyncClient) -> None:
    response = await client.post(URL, json={"name": "x"})

    assert response.status_code == 401


async def test_browser_can_read_the_rejection(settings: Settings) -> None:
    application = create_app(settings.model_copy(update={"cors_origins": [ALLOWED]}))
    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as http:
        response = await http.post(
            URL, content=project(LIMIT + 1), headers={**JSON, "Origin": ALLOWED}
        )

    assert_too_large(response)
    assert response.headers["access-control-allow-origin"] == ALLOWED


async def test_ingest_keeps_its_own_limit(client: AsyncClient, admin_client: AsyncClient) -> None:
    owner = await admin_client.post(URL, json={"name": "x"})
    endpoint = await admin_client.post(f"{URL}/{owner.json()['id']}/endpoints", json={"name": "e"})
    path = "/ingest/" + endpoint.json()["ingest_url"].rsplit("/", 1)[1]

    response = await client.post(path, content=b"a" * 100_000)

    assert response.status_code == 202, response.text
