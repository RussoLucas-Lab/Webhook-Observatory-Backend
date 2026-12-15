"""The optional read-only key. Scenarios of the `admin-auth` capability."""

import logging
import re

import pytest
from fastapi import FastAPI
from fastapi.routing import iter_route_contexts
from httpx import AsyncClient
from pydantic import SecretStr

from app.config import Settings
from tests.integration.delivery_helpers import (
    API,
    UNKNOWN_ID,
    count_rows,
    deliveries_of,
    fetch,
    ingest,
    setup_route,
)

READONLY_KEY = "test-readonly-key-not-a-real-secret-0123456789"
READER = {"Authorization": f"Bearer {READONLY_KEY}"}
DETAIL = "This API key is read-only."


@pytest.fixture
def settings(settings: Settings) -> Settings:
    return settings.model_copy(update={"readonly_api_key": SecretStr(READONLY_KEY)})


def api_routes(app: FastAPI) -> list[tuple[str, str]]:
    """Taken from the application, so a route added later is covered without editing this."""
    return [
        (method, re.sub(r"{[^}]+}", UNKNOWN_ID, context.path))
        for context in iter_route_contexts(app.routes)
        if context.path and context.path.startswith(API)
        for method in context.methods or ()
    ]


async def test_reading_is_allowed(client: AsyncClient, admin_client: AsyncClient) -> None:
    created = await admin_client.post(f"{API}/projects", json={"name": "Payments"})

    response = await client.get(f"{API}/projects", headers=READER)

    assert response.status_code == 200
    assert [item["id"] for item in response.json()["items"]] == [created.json()["id"]]


async def test_every_write_is_rejected(app: FastAPI, client: AsyncClient) -> None:
    writes = [(method, path) for method, path in api_routes(app) if method != "GET"]

    assert writes
    for method, path in writes:
        response = await client.request(method, path, headers=READER)
        assert response.status_code == 403, f"{method} {path}"
        assert response.headers["content-type"] == "application/problem+json"
        assert "www-authenticate" not in response.headers
        assert response.json()["detail"] == DETAIL


async def test_every_read_is_open(app: FastAPI, client: AsyncClient) -> None:
    reads = [path for method, path in api_routes(app) if method == "GET"]

    assert reads
    for path in reads:
        response = await client.get(path, headers=READER)
        assert response.status_code not in (401, 403), path


@pytest.mark.usefixtures("fake_dns")
async def test_rejected_writes_change_nothing(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint, [destination] = await setup_route(admin_client)
    event_id = await ingest(client, endpoint)
    [delivery] = await deliveries_of(app, event_id)
    projects = await count_rows(app, "projects")

    attempts = [
        ("POST", f"{API}/endpoints/{endpoint['id']}/revoke", None),
        ("PATCH", f"{API}/endpoints/{endpoint['id']}", {"name": "Changed"}),
        ("POST", f"{API}/projects", {"name": "Another"}),
        ("POST", f"{API}/events/{event_id}/replay", {"destination_id": destination["id"]}),
        ("POST", f"{API}/deliveries/{delivery['id']}/cancel", None),
    ]
    for method, path, body in attempts:
        response = await client.request(method, path, json=body, headers=READER)
        assert response.status_code == 403, f"{method} {path}"

    [row] = await fetch(app, "SELECT name, status FROM ingest_endpoints")
    assert (row["name"], row["status"]) == (endpoint["name"], "active")
    assert await count_rows(app, "projects") == projects
    assert await deliveries_of(app, event_id) == [delivery]


async def test_unknown_resources_look_the_same(
    client: AsyncClient, admin_client: AsyncClient
) -> None:
    created = await admin_client.post(f"{API}/projects", json={"name": "Payments"})

    responses = [
        await client.patch(f"{API}/projects/{project_id}", json={"name": "x"}, headers=READER)
        for project_id in (created.json()["id"], UNKNOWN_ID)
    ]

    assert [r.status_code for r in responses] == [403, 403]
    assert {r.json()["detail"] for r in responses} == {DETAIL}


async def test_metrics_stay_admin_only(client: AsyncClient) -> None:
    response = await client.get("/metrics", headers=READER)

    assert response.status_code == 403
    assert response.headers["content-type"] == "application/problem+json"
    assert "# HELP" not in response.text


async def test_access_reports_what_each_key_allows(
    client: AsyncClient, admin_client: AsyncClient
) -> None:
    admin = await admin_client.get(f"{API}/access")
    reader = await client.get(f"{API}/access", headers=READER)
    nobody = await client.get(f"{API}/access")

    assert (admin.status_code, admin.json()) == (200, {"access": "admin"})
    assert (reader.status_code, reader.json()) == (200, {"access": "read_only"})
    assert nobody.status_code == 401
    assert nobody.headers["www-authenticate"] == "Bearer"


async def test_key_is_unknown_when_not_configured(app: FastAPI, client: AsyncClient) -> None:
    app.state.settings = app.state.settings.model_copy(update={"readonly_api_key": None})

    reader = await client.get(f"{API}/projects", headers=READER)
    wrong = await client.get(f"{API}/projects", headers={"Authorization": "Bearer wrong-key"})

    assert reader.status_code == 401
    assert reader.headers["www-authenticate"] == wrong.headers["www-authenticate"]
    assert reader.json() == wrong.json()


async def test_readonly_key_is_not_echoed_or_logged(
    client: AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    # The app caps this logger. Here it is the test client's, and proves capture works.
    caplog.set_level(logging.DEBUG, logger="httpx")

    read = await client.get(f"{API}/projects", headers=READER)
    write = await client.post(f"{API}/projects", json={"name": "x"}, headers=READER)

    for response in (read, write):
        assert READONLY_KEY not in response.text
        assert READONLY_KEY not in str(response.headers)
    logged = "\n".join(f"{record.getMessage()} {record.__dict__}" for record in caplog.records)
    assert caplog.records
    assert READONLY_KEY not in logged


async def test_rejections_keep_a_client_request_id(client: AsyncClient, settings: Settings) -> None:
    attempts: list[dict[str, str]] = [
        {},
        {"Authorization": f"Basic {READONLY_KEY}"},
        {"Authorization": "Bearer wrong-key"},
    ]

    responses = [
        await client.get(f"{API}/projects", headers=headers | {"X-Request-ID": "same-id"})
        for headers in attempts
    ]

    assert {r.status_code for r in responses} == {401}
    assert len({r.content for r in responses}) == 1
    assert len({tuple(sorted(r.headers.items())) for r in responses}) == 1
    assert responses[0].headers["x-request-id"] == "same-id"
