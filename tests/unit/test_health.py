import asyncio
import time
from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient

from app.config import Settings
from app.health import service
from app.main import create_app

# Port 1 is closed: the connection is refused immediately.
UNREACHABLE_URL = "postgresql+asyncpg://dbuser:hunter2@127.0.0.1:1/appdb"


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    app = create_app(Settings(database_url=UNREACHABLE_URL, health_db_timeout_seconds=0.5))
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as http:
            yield http


async def test_unreachable_database_returns_503(client: AsyncClient) -> None:
    response = await client.get("/health")

    assert response.status_code == 503
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json() == {
        "type": "about:blank",
        "title": "Service Unavailable",
        "status": 503,
        "detail": "The database is unavailable.",
        "instance": "/health",
    }


async def test_failure_hides_connection_details(
    client: AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    response = await client.get("/health")

    for secret in ("127.0.0.1", "dbuser", "hunter2", "appdb", "refused", "Error"):
        assert secret not in response.text
    # Attributes too: values passed in `extra=` are not part of `caplog.text`.
    logged = "\n".join(f"{r.getMessage()} {r.__dict__}" for r in caplog.records)
    for secret in ("dbuser", "hunter2"):
        assert secret not in logged


async def test_check_does_not_hang(client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    async def never_answers(engine: object) -> None:
        await asyncio.sleep(30)

    monkeypatch.setattr(service, "_ping", never_answers)
    started = time.monotonic()

    response = await client.get("/health")

    assert response.status_code == 503
    assert time.monotonic() - started < 2


async def test_slow_connection_cleanup_does_not_delay_the_response(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cancelling a stuck query is slow too: SQLAlchemy waits up to 2 s to close the connection."""

    async def slow_to_cancel(engine: object) -> None:
        try:
            await asyncio.sleep(30)
        finally:
            await asyncio.sleep(2)

    monkeypatch.setattr(service, "_ping", slow_to_cancel)
    started = time.monotonic()

    response = await client.get("/health")

    assert response.status_code == 503
    assert time.monotonic() - started < 1.5


async def test_health_is_documented(client: AsyncClient) -> None:
    document = (await client.get("/openapi.json")).json()

    responses = document["paths"]["/health"]["get"]["responses"]
    assert {"200", "503", "500"} <= set(responses)
    assert list(responses["503"]["content"]) == ["application/problem+json"]
