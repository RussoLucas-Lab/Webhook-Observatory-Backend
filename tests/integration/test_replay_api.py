"""`POST /api/v1/events/{event_id}/replay`: what it creates, refuses and leaves alone."""

import asyncio
from typing import Any
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import text

from tests.integration.delivery_helpers import (
    API,
    UNKNOWN_ID,
    attempts_of,
    count_rows,
    create_destination,
    create_endpoint,
    create_project,
    deliveries_of,
    execute,
    finish_delivery,
    ingest,
    link,
    setup_route,
)
from tests.integration.destination_helpers import assert_problem

pytestmark = pytest.mark.usefixtures("fake_dns")

OTHER_UNKNOWN_ID = "6f1c3a7e-0000-4000-8000-000000000001"
DELIVERY_MEMBERS = {
    "id",
    "event_id",
    "destination_id",
    "status",
    "attempt_count",
    "max_attempts",
    "next_attempt_at",
    "lease_expires_at",
    "last_error_code",
    "dead_letter_reason",
    "is_replay",
    "created_at",
    "updated_at",
    "completed_at",
}


def replay_path(event_id: str) -> str:
    return f"{API}/events/{event_id}/replay"


async def replay(admin: AsyncClient, event_id: str, destination_id: str) -> Response:
    return await admin.post(replay_path(event_id), json={"destination_id": destination_id})


async def read(admin: AsyncClient, path: str) -> dict[str, Any]:
    response = await admin.get(f"{API}/{path}")
    assert response.status_code == 200, response.text
    return response.json()


async def set_status(admin: AsyncClient, destination: dict[str, Any], status: str) -> None:
    response = await admin.patch(f"{API}/destinations/{destination['id']}", json={"status": status})
    assert response.status_code == 200, response.text


async def dead_lettered_event(
    app: FastAPI, client: AsyncClient, admin: AsyncClient, **destination_body: Any
) -> tuple[str, dict[str, Any], str]:
    """An event whose only delivery is `dead_letter`: (event id, destination, delivery id)."""
    endpoint, [destination] = await setup_route(admin, **destination_body)
    event_id = await ingest(client, endpoint)
    [row] = await deliveries_of(app, event_id)
    await finish_delivery(app, row["id"], "dead_letter")
    return event_id, destination, str(row["id"])


# Replay an event to a destination


async def test_replay_a_dead_lettered_event(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    event_id, destination, original_id = await dead_lettered_event(
        app, client, admin_client, max_attempts=3
    )

    response = await replay(admin_client, event_id, destination["id"])

    assert response.status_code == 201, response.text
    body = response.json()
    assert set(body) == DELIVERY_MEMBERS
    assert body["id"] != original_id
    assert body["event_id"] == event_id
    assert body["destination_id"] == destination["id"]
    assert (body["status"], body["attempt_count"], body["max_attempts"]) == ("pending", 0, 3)
    assert body["is_replay"] is True
    assert body["next_attempt_at"] == body["created_at"]
    for member in ("lease_expires_at", "last_error_code", "dead_letter_reason", "completed_at"):
        assert body[member] is None


async def test_replay_is_readable_through_the_delivery_routes(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    event_id, destination, original_id = await dead_lettered_event(app, client, admin_client)
    replay_id = (await replay(admin_client, event_id, destination["id"])).json()["id"]

    delivery = await read(admin_client, f"deliveries/{replay_id}")
    listed = await read(admin_client, f"deliveries?event_id={event_id}")
    detail = await read(admin_client, f"events/{event_id}")

    assert delivery["is_replay"] is True
    assert {item["id"] for item in listed["items"]} == {original_id, replay_id}
    assert [item["id"] for item in detail["deliveries"]] == [original_id, replay_id]


async def test_max_attempts_is_taken_from_the_destination_now(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    event_id, destination, original_id = await dead_lettered_event(
        app, client, admin_client, max_attempts=5
    )
    patched = await admin_client.patch(
        f"{API}/destinations/{destination['id']}", json={"max_attempts": 2}
    )
    assert patched.status_code == 200

    response = await replay(admin_client, event_id, destination["id"])

    assert response.json()["max_attempts"] == 2
    assert (await read(admin_client, f"deliveries/{original_id}"))["max_attempts"] == 5


async def test_replay_after_a_successful_delivery(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint, [destination] = await setup_route(admin_client)
    event_id = await ingest(client, endpoint)
    [row] = await deliveries_of(app, event_id)
    await finish_delivery(app, row["id"], "succeeded")

    response = await replay(admin_client, event_id, destination["id"])

    assert response.status_code == 201, response.text
    assert response.json()["status"] == "pending"


async def test_event_of_a_revoked_endpoint_can_be_replayed(
    client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint, [destination] = await setup_route(admin_client)
    event_id = await ingest(client, endpoint)
    revoked = await admin_client.post(f"{API}/endpoints/{endpoint['id']}/revoke")
    assert revoked.status_code == 200

    response = await replay(admin_client, event_id, destination["id"])

    assert response.status_code == 201, response.text


async def test_event_that_never_had_a_delivery(
    client: AsyncClient, admin_client: AsyncClient
) -> None:
    project_id = await create_project(admin_client)
    endpoint = await create_endpoint(admin_client, project_id)
    event_id = await ingest(client, endpoint)
    destination = await create_destination(admin_client, project_id)

    response = await replay(admin_client, event_id, destination["id"])

    assert response.status_code == 201, response.text
    detail = await read(admin_client, f"events/{event_id}")
    assert [item["id"] for item in detail["deliveries"]] == [response.json()["id"]]


# A replay never changes the event or its earlier deliveries


async def test_event_and_earlier_delivery_are_unchanged(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint, [destination] = await setup_route(admin_client)
    sent = b'{ "b":1,  "a" :2 }'
    received = await client.post(
        f"/ingest/{endpoint['token']}?source=test&n=1",
        content=sent,
        headers={"Content-Type": "application/json", "X-Request-Id": "req_42"},
    )
    event_id = received.json()["event_id"]
    [row] = await deliveries_of(app, event_id)
    await finish_delivery(app, row["id"], "dead_letter")

    async def snapshot() -> tuple[dict[str, Any], bytes, dict[str, Any], list[dict[str, Any]]]:
        detail = await read(admin_client, f"events/{event_id}")
        # The two members a replay is meant to change: both describe the deliveries.
        del detail["deliveries"], detail["delivery_summary"]
        raw = await admin_client.get(f"{API}/events/{event_id}/body")
        delivery = await read(admin_client, f"deliveries/{row['id']}")
        return detail, raw.content, delivery, await attempts_of(app, row["id"])

    before = await snapshot()
    response = await replay(admin_client, event_id, destination["id"])
    assert response.status_code == 201, response.text

    assert await snapshot() == before
    assert before[1] == sent


async def test_earlier_delivery_still_waiting_is_not_touched(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint, [destination] = await setup_route(admin_client)
    event_id = await ingest(client, endpoint)
    [row] = await deliveries_of(app, event_id)
    await execute(
        app,
        "UPDATE deliveries SET status = 'retry_scheduled', attempt_count = 2, "
        "next_attempt_at = now() + interval '1 hour' WHERE id = :id",
        id=row["id"],
    )
    before = await read(admin_client, f"deliveries/{row['id']}")

    response = await replay(admin_client, event_id, destination["id"])

    assert response.status_code == 201, response.text
    after = await read(admin_client, f"deliveries/{row['id']}")
    assert after == before
    assert (after["status"], after["attempt_count"]) == ("retry_scheduled", 2)


# The replay destination must be an active destination of the event's project


async def test_destination_not_linked_to_the_endpoint(
    client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint, _ = await setup_route(admin_client)
    event_id = await ingest(client, endpoint)
    unlinked = await create_destination(admin_client, endpoint["project_id"], name="Other")

    response = await replay(admin_client, event_id, unlinked["id"])

    assert response.status_code == 201, response.text
    assert response.json()["destination_id"] == unlinked["id"]
    assert response.json()["is_replay"] is True


async def test_destination_unlinked_after_the_event(
    client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint, [destination] = await setup_route(admin_client)
    event_id = await ingest(client, endpoint)
    removed = await admin_client.delete(
        f"{API}/endpoints/{endpoint['id']}/destinations/{destination['id']}"
    )
    assert removed.status_code == 204

    response = await replay(admin_client, event_id, destination["id"])

    assert response.status_code == 201, response.text


@pytest.mark.parametrize("other_project", [False, True])
async def test_destination_outside_the_project_is_refused(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient, other_project: bool
) -> None:
    endpoint, _ = await setup_route(admin_client)
    event_id = await ingest(client, endpoint)
    destination_id = UNKNOWN_ID
    if other_project:
        project_id = await create_project(admin_client)
        destination_id = (await create_destination(admin_client, project_id))["id"]

    response = await replay(admin_client, event_id, destination_id)

    assert_problem(response, 422)
    [error] = response.json()["errors"]
    assert error["loc"] == ["body", "destination_id"]
    assert await count_rows(app, "deliveries") == 1


async def test_disabled_destination_is_refused_until_re_enabled(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    event_id, destination, original_id = await dead_lettered_event(app, client, admin_client)
    await set_status(admin_client, destination, "disabled")

    refused = await replay(admin_client, event_id, destination["id"])

    assert_problem(refused, 409)
    problem = refused.json()
    assert problem["title"] == "Conflict"
    assert "disabled" in problem["detail"]
    assert problem["instance"] == replay_path(event_id)
    listed = await read(admin_client, f"deliveries?event_id={event_id}")
    assert [item["id"] for item in listed["items"]] == [original_id]

    await set_status(admin_client, destination, "active")

    assert (await replay(admin_client, event_id, destination["id"])).status_code == 201


async def test_replay_waits_for_a_disable_in_progress(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    event_id, destination, _ = await dead_lettered_event(app, client, admin_client)

    async with app.state.engine.connect() as other:
        # Uncommitted: the destination row stays locked, as during a `PATCH`.
        await other.execute(
            text("UPDATE destinations SET status = 'disabled' WHERE id = :id"),
            {"id": UUID(destination["id"])},
        )
        request = asyncio.create_task(replay(admin_client, event_id, destination["id"]))
        done, _ = await asyncio.wait({request}, timeout=0.5)
        assert not done
        await other.commit()

    response = await asyncio.wait_for(request, timeout=5)

    assert response.status_code == 409, response.text
    assert await count_rows(app, "deliveries") == 1


# Replay requests are validated


@pytest.mark.parametrize("destination_known", [True, False])
async def test_unknown_event(
    app: FastAPI, admin_client: AsyncClient, destination_known: bool
) -> None:
    destination_id = OTHER_UNKNOWN_ID
    if destination_known:
        project_id = await create_project(admin_client)
        destination_id = (await create_destination(admin_client, project_id))["id"]

    response = await replay(admin_client, UNKNOWN_ID, destination_id)

    assert_problem(response, 404)
    assert await count_rows(app, "deliveries") == 0


async def test_malformed_event_id(admin_client: AsyncClient) -> None:
    response = await replay(admin_client, "not-a-uuid", UNKNOWN_ID)

    assert_problem(response, 422)
    assert response.json()["errors"][0]["loc"][-1] == "event_id"


@pytest.mark.parametrize(
    ("request_kwargs", "loc"),
    [
        ({"json": {}}, ["body", "destination_id"]),
        ({}, ["body"]),
        ({"json": []}, ["body"]),
        ({"json": {"destination_id": "not-a-uuid"}}, ["body", "destination_id"]),
        ({"json": {"destination_id": "DESTINATION", "body": '{"edited": true}'}}, ["body", "body"]),
    ],
    ids=["empty", "no-body", "not-an-object", "malformed-id", "extra-member"],
)
async def test_invalid_body(
    app: FastAPI,
    client: AsyncClient,
    admin_client: AsyncClient,
    request_kwargs: dict[str, Any],
    loc: list[str],
) -> None:
    event_id, destination, _ = await dead_lettered_event(app, client, admin_client)
    body = request_kwargs.get("json")
    if body and body.get("destination_id") == "DESTINATION":
        request_kwargs = {"json": body | {"destination_id": destination["id"]}}

    response = await admin_client.post(replay_path(event_id), **request_kwargs)

    assert_problem(response, 422)
    assert [error["loc"] for error in response.json()["errors"]] == [loc]
    assert await count_rows(app, "deliveries") == 1


# Every replay request creates its own delivery


async def test_two_replays_of_the_same_event(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint, [destination] = await setup_route(admin_client)
    event_id = await ingest(client, endpoint)

    first = await replay(admin_client, event_id, destination["id"])
    second = await replay(admin_client, event_id, destination["id"])

    assert (first.status_code, second.status_code) == (201, 201)
    assert first.json()["id"] != second.json()["id"]
    flags = [row["is_replay"] for row in await deliveries_of(app, event_id)]
    assert flags == [False, True, True]


async def test_concurrent_replays(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    event_id, destination, _ = await dead_lettered_event(app, client, admin_client)

    responses = await asyncio.gather(
        *(replay(admin_client, event_id, destination["id"]) for _ in range(5))
    )

    assert [response.status_code for response in responses] == [201] * 5
    assert len({response.json()["id"] for response in responses}) == 5
    assert sum(row["is_replay"] for row in await deliveries_of(app, event_id)) == 5


async def test_replay_to_several_destinations(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    project_id = await create_project(admin_client)
    endpoint = await create_endpoint(admin_client, project_id)
    first = await create_destination(admin_client, project_id, name="First")
    second = await create_destination(admin_client, project_id, name="Second")
    await link(admin_client, endpoint, first)
    event_id = await ingest(client, endpoint)

    for destination in (first, second):
        assert (await replay(admin_client, event_id, destination["id"])).status_code == 201

    replays = [row for row in await deliveries_of(app, event_id) if row["is_replay"]]
    assert sorted(str(row["destination_id"]) for row in replays) == sorted(
        [first["id"], second["id"]]
    )


# Replay is admin-only and exposes no secrets


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong-key"}])
async def test_unauthenticated_replay(
    app: FastAPI,
    client: AsyncClient,
    admin_client: AsyncClient,
    headers: dict[str, str],
) -> None:
    event_id, destination, _ = await dead_lettered_event(app, client, admin_client)

    response = await client.post(
        replay_path(event_id), json={"destination_id": destination["id"]}, headers=headers
    )

    assert_problem(response, 401)
    assert response.headers["www-authenticate"] == "Bearer"
    assert await count_rows(app, "deliveries") == 1


async def test_replay_responses_expose_no_secrets(
    client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint, [destination] = await setup_route(
        admin_client,
        url="https://hooks.example.com/t/url-token-777",
        auth_header={"name": "X-Hook-Key", "value": "dest-secret-123"},
    )
    event_id = await ingest(client, endpoint, b"payload-marker-555")

    created = await replay(admin_client, event_id, destination["id"])
    await set_status(admin_client, destination, "disabled")
    refused = await replay(admin_client, event_id, destination["id"])
    unknown = await replay(admin_client, event_id, UNKNOWN_ID)

    responses = (created, refused, unknown)
    assert [response.status_code for response in responses] == [201, 409, 422]
    for response in responses:
        for secret in ("dest-secret-123", "url-token-777", "payload-marker-555"):
            assert secret not in response.text
