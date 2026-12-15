"""The request body limit outside ingest. Scenarios of the `request-limits` capability."""

from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import BaseModel
from starlette.exceptions import HTTPException
from starlette.types import Message, Receive, Scope, Send

from app.body_limit import BodyLimitMiddleware
from app.config import Settings
from app.main import create_app

LIMIT = 1024


class Payload(BaseModel):
    text: str


def body_of(size: int) -> bytes:
    """A valid `Payload` of exactly `size` bytes."""
    frame = b'{"text":""}'
    return frame[:-2] + b"a" * (size - len(frame)) + frame[-2:]


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    # No database: the limit acts before anything would use one.
    settings = Settings(
        database_url="postgresql+asyncpg://u:p@127.0.0.1:1/db", max_request_body_bytes=LIMIT
    )
    app = create_app(settings)

    @app.post("/probe")
    async def with_body(payload: Payload) -> int:
        return len(payload.text)

    @app.get("/probe")
    async def without_body() -> str:
        return "ok"

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        yield http


async def post(client: AsyncClient, content: bytes | AsyncIterator[bytes], **headers: str):
    return await client.post(
        "/probe", content=content, headers={"Content-Type": "application/json", **headers}
    )


async def test_declared_length_over_the_limit_is_rejected(client: AsyncClient) -> None:
    response = await post(client, body_of(LIMIT + 1))

    assert response.status_code == 413, response.text
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["title"] == "Content Too Large"


async def chunks(content: bytes) -> AsyncIterator[bytes]:
    for start in range(0, len(content), 100):
        yield content[start : start + 100]


async def test_body_of_exactly_the_limit_is_accepted(client: AsyncClient) -> None:
    response = await post(client, body_of(LIMIT))

    assert response.status_code == 200, response.text


async def test_chunked_body_over_the_limit_is_rejected(client: AsyncClient) -> None:
    response = await post(client, chunks(body_of(LIMIT + 1)))

    assert "content-length" not in response.request.headers
    assert response.status_code == 413, response.text


async def test_chunked_body_of_exactly_the_limit_is_accepted(client: AsyncClient) -> None:
    response = await post(client, chunks(body_of(LIMIT)))

    assert response.status_code == 200, response.text


async def test_understated_content_length_is_still_counted(client: AsyncClient) -> None:
    response = await post(client, body_of(LIMIT + 1), **{"Content-Length": "10"})

    assert response.status_code == 413, response.text


async def test_route_without_a_body_ignores_an_oversized_one(client: AsyncClient) -> None:
    response = await client.request("GET", "/probe", content=body_of(LIMIT + 1))

    assert response.status_code == 200, response.text


async def test_rejection_does_not_echo_the_body(client: AsyncClient) -> None:
    response = await post(client, b'{"text":"s3cr3t-value' + b"a" * LIMIT + b'"}')

    assert response.status_code == 413
    assert "s3cr3t-value" not in response.text


async def test_declared_length_is_rejected_before_the_body_is_read() -> None:
    async def read_body(scope: Scope, receive: Receive, send: Send) -> None:
        await receive()

    async def receive() -> Message:
        pytest.fail("the body was read")

    async def send(message: Message) -> None:
        pass

    headers = [(b"content-length", b"31457280")]
    scope = {"type": "http", "path": "/api/v1/projects", "headers": headers}

    with pytest.raises(HTTPException) as rejection:
        await BodyLimitMiddleware(read_body, max_bytes=LIMIT)(scope, receive, send)

    assert rejection.value.status_code == 413
