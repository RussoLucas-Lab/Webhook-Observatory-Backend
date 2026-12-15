"""The per-client limiter and its middleware, with a fake clock and no database."""

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.config import Settings
from app.demo.limits import (
    DEMO_WEBHOOK_LIMIT,
    GENERAL_LIMIT,
    MAX_CLIENTS,
    FixedWindowLimiter,
    bucket_of,
)
from app.main import create_app

ORIGIN = "http://localhost:5173"


class Clock:
    def __init__(self, now: float = 600.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def test_limit_and_reset() -> None:
    clock = Clock(600.0)
    limiter = FixedWindowLimiter(clock)

    allowed = [limiter.hit("demo_webhooks", "a") for _ in range(DEMO_WEBHOOK_LIMIT)]

    assert allowed == [None] * DEMO_WEBHOOK_LIMIT
    assert limiter.hit("demo_webhooks", "a") == 60
    clock.now = 659.5
    assert limiter.hit("demo_webhooks", "a") == 1
    clock.now = 660.0
    assert limiter.hit("demo_webhooks", "a") is None


def test_buckets_and_clients_are_independent() -> None:
    limiter = FixedWindowLimiter(Clock())
    for _ in range(DEMO_WEBHOOK_LIMIT):
        limiter.hit("demo_webhooks", "a")

    assert limiter.hit("demo_webhooks", "a") is not None
    assert limiter.hit("general", "a") is None
    assert limiter.hit("demo_webhooks", "b") is None


def test_memory_is_bounded() -> None:
    limiter = FixedWindowLimiter(Clock())

    results = [limiter.hit("general", f"client-{n}") for n in range(20_000)]

    assert len(limiter.counts) == MAX_CLIENTS + 1
    # The addresses over the bound share one counter, and so one limit.
    assert results[MAX_CLIENTS:].count(None) == GENERAL_LIMIT


def test_which_requests_are_limited() -> None:
    def bucket(method: str, path: str, preflight: bool = False) -> str | None:
        headers = [(b"access-control-request-method", b"GET")] if preflight else []
        return bucket_of({"method": method, "path": path, "headers": headers})

    assert bucket("GET", "/health") is None
    assert bucket("POST", "/demo/receivers/success") is None
    assert bucket("OPTIONS", "/api/v1/events", preflight=True) is None
    assert bucket("POST", "/demo/webhooks") == "demo_webhooks"
    assert bucket("GET", "/demo/webhooks") == "general"
    assert bucket("OPTIONS", "/api/v1/events") == "general"
    assert bucket("GET", "/api/v1/events") == "general"
    assert bucket("POST", "/health") == "general"


def demo_app() -> FastAPI:
    # No lifespan and a closed port: these requests never reach the database.
    return create_app(
        Settings(
            database_url="postgresql+asyncpg://u:p@127.0.0.1:1/db",
            readonly_api_key="read-only-key-that-is-long-enough-0123456789",
            demo_mode=True,
            client_ip_header="",
            cors_origins=ORIGIN,
        )
    )


def client_of(app: FastAPI, address: str = "198.51.100.1") -> AsyncClient:
    transport = ASGITransport(app=app, client=(address, 50000))
    return AsyncClient(transport=transport, base_url="http://test")


async def test_rejection_is_readable_and_exempt_paths_stay_open() -> None:
    app = demo_app()
    async with client_of(app) as client:
        responses = [await client.get("/anything") for _ in range(GENERAL_LIMIT)]
        rejected = await client.get("/anything", headers={"Origin": ORIGIN})
        preflight = await client.options(
            "/anything", headers={"Origin": ORIGIN, "Access-Control-Request-Method": "GET"}
        )
        receiver = await client.post("/demo/receivers/success")

    assert {r.status_code for r in responses} == {404}
    assert rejected.status_code == 429
    assert rejected.headers["content-type"] == "application/problem+json"
    assert rejected.json()["status"] == 429
    assert 1 <= int(rejected.headers["retry-after"]) <= 60
    assert rejected.headers["access-control-allow-origin"] == ORIGIN
    exposed = rejected.headers["access-control-expose-headers"]
    assert "Retry-After" in exposed
    assert "X-Request-ID" in exposed
    assert rejected.headers["x-request-id"]
    assert preflight.status_code == 200
    assert receiver.status_code == 200

    async with client_of(app, "198.51.100.2") as other:
        assert (await other.get("/anything")).status_code == 404
