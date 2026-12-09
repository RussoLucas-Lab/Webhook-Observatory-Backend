import logging
from collections.abc import AsyncIterator

import pytest
from fastapi import APIRouter, HTTPException
from httpx import ASGITransport, AsyncClient
from pydantic import BaseModel

from app.config import Settings
from app.main import create_app

PROBLEM = "application/problem+json"


class Payload(BaseModel):
    count: int


router = APIRouter()


@router.get("/test/conflict")
async def conflict() -> None:
    raise HTTPException(status_code=409, detail="Name already taken")


@router.post("/test/count")
async def count(payload: Payload) -> Payload:
    return payload


@router.get("/test/boom/{item}")
async def boom(item: str) -> None:
    raise RuntimeError("boom-internal-detail")


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    app = create_app(Settings(database_url="postgresql+asyncpg://u:p@127.0.0.1:1/db"))
    app.include_router(router)
    # Starlette re-raises after answering a 500; we want to assert on the response.
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as http:
        yield http


async def test_unknown_route(client: AsyncClient) -> None:
    response = await client.get("/does-not-exist?token=abc")

    assert response.status_code == 404
    assert response.headers["content-type"] == PROBLEM
    assert response.json() == {
        "type": "about:blank",
        "title": "Not Found",
        "status": 404,
        "detail": "Not Found",
        "instance": "/does-not-exist",
    }


async def test_method_not_allowed_keeps_allow_header(client: AsyncClient) -> None:
    response = await client.post("/health")

    assert response.status_code == 405
    assert response.headers["content-type"] == PROBLEM
    assert response.headers["allow"] == "GET"
    assert response.json()["title"] == "Method Not Allowed"


async def test_deliberate_error(client: AsyncClient) -> None:
    response = await client.get("/test/conflict")

    assert response.status_code == 409
    assert response.headers["content-type"] == PROBLEM
    assert response.json()["title"] == "Conflict"
    assert response.json()["detail"] == "Name already taken"


async def test_invalid_body_field(client: AsyncClient) -> None:
    response = await client.post("/test/count", json={"count": "not-a-number"})

    assert response.status_code == 422
    assert response.headers["content-type"] == PROBLEM
    [error] = response.json()["errors"]
    assert error["loc"][-1] == "count"
    assert error["msg"]
    assert set(error) == {"loc", "msg"}


async def test_submitted_values_are_not_echoed(client: AsyncClient) -> None:
    response = await client.post("/test/count", json={"count": "s3cr3t-value"})

    assert response.status_code == 422
    assert "s3cr3t-value" not in response.text


async def test_malformed_json(client: AsyncClient) -> None:
    response = await client.post(
        "/test/count", content="{not json", headers={"Content-Type": "application/json"}
    )

    assert response.status_code == 422
    assert response.headers["content-type"] == PROBLEM
    assert response.json()["errors"]


async def test_unhandled_exception_does_not_leak(
    client: AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    response = await client.get("/test/boom/path-token")

    assert response.status_code == 500
    assert response.headers["content-type"] == PROBLEM
    assert response.json()["title"] == "Internal Server Error"
    for leaked in ("boom-internal-detail", "RuntimeError", "Traceback"):
        assert leaked not in response.text

    [record] = [r for r in caplog.records if r.name == "app.errors"]
    assert record.levelno == logging.ERROR
    assert record.exc_info is not None
    assert record.getMessage() == "request.unhandled_error"
    assert (record.method, record.route) == ("GET", "/test/boom/{item}")
    assert "path-token" not in f"{record.getMessage()} {record.__dict__}"


@pytest.mark.parametrize(
    "path", ["/ingest/s3cr3t-token", "/ingest/s3cr3t-token/extra", "//ingest/s3cr3t-token"]
)
async def test_ingest_token_is_masked_in_instance(client: AsyncClient, path: str) -> None:
    # Absolute: httpx would read a leading `//` as a host name.
    response = await client.get(f"http://test{path}")

    assert response.json()["instance"] == "/ingest/[REDACTED]"
    assert "s3cr3t-token" not in response.text
