"""Real error bodies against the schemas the OpenAPI document declares."""

from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from pydantic import BaseModel, ConfigDict

from app.errors import ProblemDetail, ValidationProblemDetail
from tests.integration.delivery_helpers import (
    API,
    UNKNOWN_ID,
    create_destination,
    create_endpoint,
    create_project,
    finish_delivery,
    ingest,
    setup_route,
)

pytestmark = pytest.mark.usefixtures("fake_dns")


class StrictProblem(ProblemDetail):
    model_config = ConfigDict(extra="forbid")


class StrictValidationProblem(ValidationProblemDetail):
    model_config = ConfigDict(extra="forbid")


def conforms(
    response: Response, app: FastAPI, model: type[BaseModel], method: str, template: str
) -> dict[str, Any]:
    """The body validates strictly and matches the schema the operation declares for its status."""
    assert response.headers["content-type"] == "application/problem+json"
    body = response.json()
    model.model_validate(body)

    document = app.openapi()
    ref = document["paths"][template][method]["responses"][str(response.status_code)]["content"][
        "application/problem+json"
    ]["schema"]["$ref"]
    schema = document["components"]["schemas"][ref.rsplit("/", 1)[1]]
    assert set(body) <= set(schema["properties"])
    assert set(schema["required"]) <= set(body)
    return body  # type: ignore[no-any-return]


async def test_real_401(client: AsyncClient, app: FastAPI) -> None:
    response = await client.get(f"{API}/projects")

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    body = conforms(response, app, StrictProblem, "get", "/api/v1/projects")
    assert body["detail"] == "Missing or invalid admin API key."


async def test_real_404(admin_client: AsyncClient, app: FastAPI) -> None:
    path = f"{API}/projects/{UNKNOWN_ID}"
    response = await admin_client.get(path)

    assert response.status_code == 404
    body = conforms(response, app, StrictProblem, "get", "/api/v1/projects/{project_id}")
    assert body["detail"] == "Project not found."
    assert body["instance"] == path


async def test_real_409_revoked_endpoint(admin_client: AsyncClient, app: FastAPI) -> None:
    endpoint = await create_endpoint(admin_client, await create_project(admin_client))
    await admin_client.post(f"{API}/endpoints/{endpoint['id']}/revoke")

    response = await admin_client.patch(f"{API}/endpoints/{endpoint['id']}", json={"name": "x"})

    assert response.status_code == 409
    body = conforms(response, app, StrictProblem, "patch", "/api/v1/endpoints/{endpoint_id}")
    assert body["title"] == "Conflict"


async def test_real_409_cancel_finished_delivery(
    admin_client: AsyncClient, client: AsyncClient, app: FastAPI
) -> None:
    endpoint, _ = await setup_route(admin_client)
    event_id = await ingest(client, endpoint)
    deliveries = (await admin_client.get(f"{API}/deliveries", params={"event_id": event_id})).json()
    delivery_id = deliveries["items"][0]["id"]
    await finish_delivery(app, delivery_id, "succeeded")

    response = await admin_client.post(f"{API}/deliveries/{delivery_id}/cancel")

    assert response.status_code == 409
    conforms(response, app, StrictProblem, "post", "/api/v1/deliveries/{delivery_id}/cancel")


async def test_real_422_query(admin_client: AsyncClient, app: FastAPI) -> None:
    response = await admin_client.get(f"{API}/projects", params={"limit": 0})

    assert response.status_code == 422
    body = conforms(response, app, StrictValidationProblem, "get", "/api/v1/projects")
    assert ["query", "limit"] in [e["loc"] for e in body["errors"]]


async def test_real_422_cursor_is_not_echoed(admin_client: AsyncClient, app: FastAPI) -> None:
    response = await admin_client.get(f"{API}/projects", params={"cursor": "s3cr3t-cursor-value"})

    assert response.status_code == 422
    conforms(response, app, StrictValidationProblem, "get", "/api/v1/projects")
    assert "s3cr3t-cursor-value" not in response.text


async def test_real_422_unsafe_destination_url(admin_client: AsyncClient, app: FastAPI) -> None:
    project_id = await create_project(admin_client)

    response = await admin_client.post(
        f"{API}/projects/{project_id}/destinations",
        json={"name": "Bad", "url": "ftp://hooks.example.com/x"},
    )

    assert response.status_code == 422
    body = conforms(
        response,
        app,
        StrictValidationProblem,
        "post",
        "/api/v1/projects/{project_id}/destinations",
    )
    assert ["body", "url"] in [e["loc"] for e in body["errors"]]


async def test_real_422_cross_project_link_has_errors(
    admin_client: AsyncClient, app: FastAPI
) -> None:
    endpoint = await create_endpoint(admin_client, await create_project(admin_client))
    destination = await create_destination(admin_client, await create_project(admin_client))

    response = await admin_client.put(
        f"{API}/endpoints/{endpoint['id']}/destinations/{destination['id']}"
    )

    assert response.status_code == 422
    body = conforms(
        response,
        app,
        StrictValidationProblem,
        "put",
        "/api/v1/endpoints/{endpoint_id}/destinations/{destination_id}",
    )
    assert body["detail"] == "Endpoint and destination belong to different projects."
    assert body["errors"][0]["loc"] == ["path", "destination_id"]


async def test_real_ingest_signature_401(
    client: AsyncClient, admin_client: AsyncClient, app: FastAPI
) -> None:
    project_id = await create_project(admin_client)
    response = await admin_client.post(
        f"{API}/projects/{project_id}/endpoints",
        json={"name": "Signed", "signature_secret": "a-shared-secret"},
    )
    endpoint = response.json()

    response = await client.post(f"/ingest/{endpoint['token']}", content=b"{}")

    assert response.status_code == 401
    assert "www-authenticate" not in response.headers
    body = conforms(response, app, StrictProblem, "post", "/ingest/{token}")
    assert body["instance"] == "/ingest/[REDACTED]"
