"""`X-Request-ID` on every kind of response, and its CORS exposure. Log records are in
`test_ingest_logging.py`."""

import logging
import uuid
from collections.abc import Callable
from typing import Any

import pytest
from fastapi import APIRouter, FastAPI
from httpx import ASGITransport, AsyncClient, Response

from app.config import Settings
from app.main import create_app
from tests.integration.delivery_helpers import API, UNKNOWN_ID
from tests.integration.test_ingest import (
    accepted,
    create_endpoint,
    set_status,
    small_limit,  # noqa: F401  (fixture)
    url,
)

ALLOWED = "http://localhost:5173"
NO_DATABASE = "postgresql+asyncpg://u:p@127.0.0.1:1/db"

boom_router = APIRouter()


@boom_router.get("/test/boom/{item}")
async def boom(item: str) -> None:
    raise RuntimeError("boom-internal-detail")


def request_id(response: Response) -> str:
    [value] = response.headers.get_list("x-request-id")
    assert value
    return value


async def test_generated_and_different_per_request(client: AsyncClient) -> None:
    first = request_id(await client.get("/health"))
    second = request_id(await client.get("/health"))

    assert str(uuid.UUID(first)) == first
    assert first != second


async def test_present_on_admin_api_errors(client: AsyncClient, admin_client: AsyncClient) -> None:
    responses = [
        await client.get(f"{API}/projects"),
        await admin_client.get(f"{API}/projects/{UNKNOWN_ID}"),
        await admin_client.post(f"{API}/projects", json={}),
        await client.get("/no/such/route"),
    ]

    assert [response.status_code for response in responses] == [401, 404, 422, 404]
    for response in responses:
        assert response.headers["content-type"] == "application/problem+json"
        request_id(response)


@pytest.mark.usefixtures("small_limit")
async def test_present_on_ingest_responses(client: AsyncClient, admin_client: AsyncClient) -> None:
    endpoint = await create_endpoint(admin_client)

    responses = [
        await client.post(url(endpoint), content=b"x"),
        await client.post("/ingest/unknown-token-xyz", content=b"x"),
        await client.get(url(endpoint)),
        await client.post(url(endpoint), content=b"x" * 2048),
    ]

    assert [response.status_code for response in responses] == [202, 404, 405, 413]
    for response in responses:
        assert endpoint["token"] not in request_id(response)


async def test_present_on_an_unexpected_failure(app: FastAPI) -> None:
    app.include_router(boom_router)
    # Starlette re-raises after answering a 500; we want the response.
    transport = ASGITransport(app=app, raise_app_exceptions=False)

    async with AsyncClient(transport=transport, base_url="http://test") as http:
        generated = await http.get("/test/boom/x")
        supplied = await http.get("/test/boom/x", headers={"X-Request-ID": "req_42"})

    assert generated.status_code == 500
    assert generated.headers["content-type"] == "application/problem+json"
    assert str(uuid.UUID(request_id(generated)))
    assert request_id(supplied) == "req_42"
    assert "req_42" not in supplied.text


async def test_present_when_the_database_is_down() -> None:
    app = create_app(Settings(database_url=NO_DATABASE, health_db_timeout_seconds=0.5))

    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as http:
            response = await http.get("/health")

    assert response.status_code == 503
    assert response.headers["content-type"] == "application/problem+json"
    request_id(response)


async def test_error_bodies_are_unchanged(client: AsyncClient, admin_client: AsyncClient) -> None:
    disabled = await create_endpoint(admin_client)
    revoked = await create_endpoint(admin_client)
    await set_status(admin_client, disabled, "disabled")
    await set_status(admin_client, revoked, "revoked")

    paths = [url(disabled), url(revoked), "/ingest/unknown-token-xyz"]
    responses = [await client.post(path, content=b"x") for path in paths]

    assert [response.status_code for response in responses] == [404, 404, 404]
    assert len({response.content for response in responses}) == 1
    assert len({response.headers["content-type"] for response in responses}) == 1
    assert len({request_id(response) for response in responses}) == 3
    assert set(responses[0].json()) == {"type", "title", "status", "detail", "instance"}


async def test_senders_request_id_is_echoed_and_still_stored(
    client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint = await create_endpoint(admin_client)

    response = await client.post(url(endpoint), headers={"X-Request-Id": "req_42"})

    assert request_id(response) == "req_42"
    event = await accepted(response, admin_client)
    assert event["headers"]["x-request-id"] == "req_42"


async def test_ignored_values_reach_neither_headers_nor_logs(
    client: AsyncClient, log_lines: Callable[..., Any]
) -> None:
    lines = log_lines(logging.DEBUG)
    values = ["ignored value", 'ignored"id', '{"ignored":1}', "ignored;drop", ""]

    for value in values:
        headers = {"X-Request-ID": value}
        health = await client.get("/health", headers=headers)
        # A request that writes a record, so that there is output to search.
        rejected = await client.post("/ingest/unknown-token-xyz", headers=headers)

        assert (health.status_code, rejected.status_code) == (200, 404)
        for response in (health, rejected):
            assert str(uuid.UUID(request_id(response)))

    records = lines("ingest.rejected")
    assert len(records) == len(values)
    # Parsed values: in the raw line, quotes would be escaped and hide a match.
    written = [str(member) for record in lines() for member in record.values()]
    for value in filter(None, values):
        assert not [member for member in written if value in member]


# CORS. No database: `/health` answers 503, which carries the same headers.


async def cors_request(
    cors_origins: str, method: str, path: str, headers: dict[str, str]
) -> Response:
    settings = Settings(
        database_url=NO_DATABASE, cors_origins=cors_origins, health_db_timeout_seconds=0.5
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as http:
            return await http.request(method, path, headers={"Origin": ALLOWED, **headers})


async def test_header_is_exposed_to_an_allowed_origin() -> None:
    response = await cors_request(ALLOWED, "GET", "/health", {})

    request_id(response)
    assert response.headers["access-control-allow-origin"] == ALLOWED
    assert "X-Request-ID" in response.headers["access-control-expose-headers"]


async def test_preflight_allows_the_header_and_carries_an_id() -> None:
    response = await cors_request(
        ALLOWED,
        "OPTIONS",
        f"{API}/projects",
        {
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "x-request-id",
        },
    )

    assert response.status_code == 200
    assert "x-request-id" in response.headers["access-control-allow-headers"].lower()
    request_id(response)


async def test_unexpected_failure_has_no_cors_headers() -> None:
    """A known limit: Starlette answers an unhandled error outside the CORS middleware."""
    app = create_app(Settings(database_url=NO_DATABASE, cors_origins=ALLOWED))
    app.include_router(boom_router)
    transport = ASGITransport(app=app, raise_app_exceptions=False)

    async with AsyncClient(transport=transport, base_url="http://test") as http:
        response = await http.get("/test/boom/x", headers={"Origin": ALLOWED})

    assert response.status_code == 500
    request_id(response)
    assert not [name for name in response.headers if name.startswith("access-control-")]


async def test_no_cors_headers_when_cors_is_disabled() -> None:
    response = await cors_request("", "GET", "/health", {})

    request_id(response)
    assert not [name for name in response.headers if name.startswith("access-control-")]
