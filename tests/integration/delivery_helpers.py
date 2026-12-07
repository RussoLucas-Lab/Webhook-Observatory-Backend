"""Setup shared by the delivery tests: routes, ingest, and direct database access."""

from typing import Any
from uuid import UUID

from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import text

API = "/api/v1"
UNKNOWN_ID = "6f1c3a7e-0000-4000-8000-000000000000"
DESTINATION_URL = "https://hooks.example.com/orders"


async def create_project(admin: AsyncClient) -> str:
    response = await admin.post(f"{API}/projects", json={"name": "Payments"})
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def create_endpoint(admin: AsyncClient, project_id: str) -> dict[str, Any]:
    response = await admin.post(f"{API}/projects/{project_id}/endpoints", json={"name": "Stripe"})
    assert response.status_code == 201, response.text
    return response.json()


async def create_destination(admin: AsyncClient, project_id: str, **body: Any) -> dict[str, Any]:
    body = {"name": "Orders", "url": DESTINATION_URL} | body
    response = await admin.post(f"{API}/projects/{project_id}/destinations", json=body)
    assert response.status_code == 201, response.text
    return response.json()


async def link(admin: AsyncClient, endpoint: dict[str, Any], destination: dict[str, Any]) -> None:
    response = await admin.put(f"{API}/endpoints/{endpoint['id']}/destinations/{destination['id']}")
    assert response.status_code == 204, response.text


async def setup_route(
    admin: AsyncClient, destinations: int = 1, **destination_body: Any
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """An endpoint linked to `destinations` active destinations of the same project."""
    project_id = await create_project(admin)
    endpoint = await create_endpoint(admin, project_id)
    created = []
    for index in range(destinations):
        destination = await create_destination(
            admin, project_id, **({"name": f"Destination {index}"} | destination_body)
        )
        await link(admin, endpoint, destination)
        created.append(destination)
    return endpoint, created


async def ingest(
    client: AsyncClient, endpoint: dict[str, Any], body: bytes = b"{}", **headers: str
) -> str:
    """Post through the public route and return the event id."""
    response = await client.post(f"/ingest/{endpoint['token']}", content=body, headers=headers)
    assert response.status_code == 202, response.text
    return response.json()["event_id"]


async def fetch(app: FastAPI, sql: str, **params: Any) -> list[dict[str, Any]]:
    async with app.state.engine.connect() as connection:
        result = await connection.execute(text(sql), params)
        return [dict(row) for row in result.mappings()]


async def deliveries_of(app: FastAPI, event_id: str) -> list[dict[str, Any]]:
    return await fetch(
        app,
        "SELECT * FROM deliveries WHERE event_id = :event_id ORDER BY created_at, id",
        event_id=UUID(event_id),
    )


async def attempts_of(app: FastAPI, delivery_id: UUID | str) -> list[dict[str, Any]]:
    return await fetch(
        app,
        "SELECT * FROM delivery_attempts WHERE delivery_id = :id ORDER BY attempt_number",
        id=UUID(str(delivery_id)),
    )


async def count_rows(app: FastAPI, table: str) -> int:
    [row] = await fetch(app, f"SELECT count(*) AS n FROM {table}")  # noqa: S608  (test helper)
    return int(row["n"])


async def finish_delivery(app: FastAPI, delivery_id: UUID | str, status: str) -> None:
    """Put a delivery in a terminal state without going through the worker."""
    reason = "'non_retryable_response'" if status == "dead_letter" else "NULL"
    async with app.state.engine.begin() as connection:
        await connection.execute(
            text(
                "UPDATE deliveries SET status = :status, completed_at = now(), "  # noqa: S608
                f"dead_letter_reason = {reason} WHERE id = :id"
            ),
            {"status": status, "id": UUID(str(delivery_id))},
        )


async def execute(app: FastAPI, sql: str, **params: Any) -> None:
    async with app.state.engine.begin() as connection:
        await connection.execute(text(sql), params)


async def delivery_row(app: FastAPI, delivery_id: UUID | str) -> dict[str, Any]:
    [row] = await fetch(app, "SELECT * FROM deliveries WHERE id = :id", id=UUID(str(delivery_id)))
    return row


async def expire_leases(app: FastAPI) -> None:
    """What time would do, without waiting `LEASE_SECONDS`."""
    await execute(
        app,
        "UPDATE deliveries SET lease_expires_at = now() - interval '1 second' "
        "WHERE status = 'processing'",
    )


async def make_due(app: FastAPI) -> None:
    await execute(
        app, "UPDATE deliveries SET next_attempt_at = now() WHERE status = 'retry_scheduled'"
    )
