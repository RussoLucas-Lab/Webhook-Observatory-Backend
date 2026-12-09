import logging
import re

import pytest
from fastapi import FastAPI
from fastapi.routing import iter_route_contexts
from httpx import AsyncClient, Response

from app.config import Settings

PROJECTS = "/api/v1/projects"
WRONG_KEY = "leaked-candidate-key-0001"


def admin_key(settings: Settings) -> str:
    return settings.admin_api_key.get_secret_value()


def assert_unauthorized(response: Response) -> None:
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["status"] == 401
    assert response.json()["title"] == "Unauthorized"


@pytest.mark.parametrize("scheme", ["Bearer", "bearer"])
async def test_valid_key_is_accepted(client: AsyncClient, settings: Settings, scheme: str) -> None:
    headers = {"Authorization": f"{scheme} {admin_key(settings)}"}

    assert (await client.get(PROJECTS, headers=headers)).status_code == 200


async def test_health_stays_public(client: AsyncClient) -> None:
    assert (await client.get("/health")).status_code != 401


async def test_every_failure_gets_the_same_401(client: AsyncClient, settings: Settings) -> None:
    key = admin_key(settings)
    attempts: list[dict[str, str | bytes]] = [
        {},
        {"Authorization": f"Basic {key}"},
        {"Authorization": f"Bearer {WRONG_KEY}"},
        {"Authorization": "Bearer "},
        {"Authorization": "Bearer"},
        {"Authorization": key},
        # Non-ASCII bytes: must not become a 500.
        {"Authorization": "Bearer ñandú".encode("latin-1")},
    ]

    responses = [await client.get(PROJECTS, headers=headers) for headers in attempts]

    for response in responses:
        assert_unauthorized(response)
    assert len({response.content for response in responses}) == 1
    # `X-Request-ID` names the request, not the failure: it is the one header allowed to differ.
    assert all(response.headers["x-request-id"] for response in responses)
    headers_without_id = {
        tuple(sorted((k, v) for k, v in response.headers.items() if k != "x-request-id"))
        for response in responses
    }
    assert len(headers_without_id) == 1


async def test_every_admin_route_is_protected(app: FastAPI, client: AsyncClient) -> None:
    """Taken from the application, so a route added later is covered without editing this."""
    routes = [
        (method, re.sub(r"{[^}]+}", "6f1c3a7e-0000-4000-8000-000000000000", context.path))
        for context in iter_route_contexts(app.routes)
        if context.path and context.path.startswith("/api/v1")
        for method in context.methods or ()
    ]

    # `/metrics` is outside `/api/v1`, so it is listed by hand: a regression guard against
    # someone removing its `require_admin`.
    routes.append(("GET", "/metrics"))

    assert routes
    for method, path in routes:
        assert_unauthorized(await client.request(method, path))


async def test_metrics_and_the_admin_api_fail_alike(client: AsyncClient) -> None:
    headers = {"Authorization": f"Bearer {WRONG_KEY}"}

    metrics = await client.get("/metrics", headers=headers)
    projects = await client.get(PROJECTS, headers=headers)

    assert_unauthorized(metrics)
    assert_unauthorized(projects)
    # The body names the path in `instance`; everything else is identical.
    assert {**metrics.json(), "instance": None} == {**projects.json(), "instance": None}
    assert metrics.headers["www-authenticate"] == projects.headers["www-authenticate"]


async def test_wrong_key_is_not_echoed(client: AsyncClient) -> None:
    response = await client.get(PROJECTS, headers={"Authorization": f"Bearer {WRONG_KEY}"})

    assert WRONG_KEY not in response.text
    assert WRONG_KEY not in str(response.headers)


async def test_keys_are_not_logged(
    client: AsyncClient, settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    key = admin_key(settings)
    caplog.set_level(logging.DEBUG)
    # The app caps this logger. Here it is the test client's, and proves capture works.
    caplog.set_level(logging.DEBUG, logger="httpx")

    await client.get(PROJECTS, headers={"Authorization": f"Bearer {key}"})
    await client.get(PROJECTS, headers={"Authorization": f"Bearer {WRONG_KEY}"})

    logged = "\n".join(f"{record.getMessage()} {record.__dict__}" for record in caplog.records)
    assert caplog.records
    assert key not in logged
    assert WRONG_KEY not in logged


async def test_openapi_declares_bearer_on_admin_operations_only(client: AsyncClient) -> None:
    document = (await client.get("/openapi.json")).json()

    schemes = document["components"]["securitySchemes"]
    bearer = [
        name
        for name, scheme in schemes.items()
        if scheme["type"] == "http" and scheme["scheme"] == "bearer"
    ]
    assert len(bearer) == 1
    requirement = {bearer[0]: []}
    admin_operations = [
        operation
        for path, operations in document["paths"].items()
        if path.startswith("/api/v1")
        for operation in operations.values()
    ]
    assert admin_operations
    assert all(requirement in operation["security"] for operation in admin_operations)
    assert requirement not in document["paths"]["/health"]["get"].get("security", [])


async def test_unauthenticated_write_creates_nothing(
    client: AsyncClient, auth_headers: dict[str, str]
) -> None:
    response = await client.post(
        PROJECTS, json={"name": "Payments"}, headers={"Authorization": f"Bearer {WRONG_KEY}"}
    )

    assert_unauthorized(response)
    listing = await client.get(PROJECTS, headers=auth_headers)
    assert listing.json()["items"] == []
