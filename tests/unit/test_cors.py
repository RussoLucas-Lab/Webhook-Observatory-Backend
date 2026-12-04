from httpx import ASGITransport, AsyncClient, Response

from app.config import Settings
from app.main import create_app

ALLOWED = "http://localhost:5173"


async def request(
    method: str, cors_origins: str, origin: str, extra: dict[str, str] | None = None
) -> Response:
    settings = Settings(
        database_url="postgresql+asyncpg://u:p@127.0.0.1:1/db", cors_origins=cors_origins
    )
    transport = ASGITransport(app=create_app(settings))
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # CORS is global middleware, so any path shows its behavior.
        return await client.request(
            method, "/anything", headers={"Origin": origin, **(extra or {})}
        )


async def test_cors_disabled_by_default() -> None:
    response = await request("GET", "", ALLOWED)

    assert "access-control-allow-origin" not in response.headers


async def test_allowed_origin_preflight() -> None:
    response = await request("OPTIONS", ALLOWED, ALLOWED, {"Access-Control-Request-Method": "GET"})

    assert response.headers["access-control-allow-origin"] == ALLOWED


async def test_disallowed_origin() -> None:
    response = await request("GET", ALLOWED, "http://evil.example")

    assert "access-control-allow-origin" not in response.headers
