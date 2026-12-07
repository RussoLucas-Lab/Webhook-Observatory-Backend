"""The read API for deliveries and their attempts."""

import asyncio
from typing import Any
from uuid import UUID

import pytest
import respx
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import text

from app.config import Settings
from app.worker.claim import claim_batch, claim_in_transaction
from tests.integration.delivery_helpers import (
    API,
    UNKNOWN_ID,
    attempts_of,
    create_destination,
    create_endpoint,
    create_project,
    deliveries_of,
    delivery_row,
    execute,
    fetch,
    finish_delivery,
    ingest,
    link,
    setup_route,
)
from tests.integration.destination_helpers import SECRET, auth, walk
from tests.integration.worker_helpers import run_worker

pytestmark = pytest.mark.usefixtures("fake_dns")

DELIVERIES = f"{API}/deliveries"
DELIVERY_KEYS = {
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
ATTEMPT_KEYS = {
    "id",
    "delivery_id",
    "attempt_number",
    "outcome",
    "http_status",
    "error_code",
    "error_message",
    "response_excerpt",
    "started_at",
    "finished_at",
    "duration_ms",
}


def assert_problem(response: Response, status: int, loc: list[str] | None = None) -> None:
    assert response.status_code == status, response.text
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["status"] == status
    if loc is not None:
        assert loc in [error["loc"] for error in response.json()["errors"]]


async def ids(admin: AsyncClient, **params: Any) -> list[str]:
    response = await admin.get(DELIVERIES, params=params)
    assert response.status_code == 200, response.text
    return [item["id"] for item in response.json()["items"]]


async def insert_attempt(app: FastAPI, delivery_id: str) -> None:
    """A finished, successful first attempt."""
    await fetch_none(
        app,
        "INSERT INTO delivery_attempts (id, delivery_id, attempt_number, outcome, http_status, "
        "response_excerpt, started_at, finished_at, duration_ms) VALUES (gen_random_uuid(), "
        ":id, 1, 'success', 200, 'ok', now(), now(), 12)",
        id=UUID(delivery_id),
    )


async def fetch_none(app: FastAPI, sql: str, **params: Any) -> None:
    async with app.state.engine.begin() as connection:
        await connection.execute(text(sql), params)


# Representation


async def test_new_delivery_shape(
    client: AsyncClient, admin_client: AsyncClient, app: FastAPI
) -> None:
    endpoint, [destination] = await setup_route(admin_client, max_attempts=3)
    event_id = await ingest(client, endpoint)
    [row] = await deliveries_of(app, event_id)

    response = await admin_client.get(f"{DELIVERIES}/{row['id']}")

    assert response.status_code == 200
    delivery = response.json()
    assert set(delivery) == DELIVERY_KEYS
    assert delivery["event_id"] == event_id
    assert delivery["destination_id"] == destination["id"]
    assert delivery["status"] == "pending"
    assert delivery["attempt_count"] == 0
    assert delivery["max_attempts"] == 3
    assert delivery["is_replay"] is False
    for member in ("lease_expires_at", "last_error_code", "dead_letter_reason", "completed_at"):
        assert delivery[member] is None


async def test_unknown_and_malformed_ids(admin_client: AsyncClient) -> None:
    for suffix in ("", "/attempts"):
        assert_problem(await admin_client.get(f"{DELIVERIES}/{UNKNOWN_ID}{suffix}"), 404)
        assert_problem(
            await admin_client.get(f"{DELIVERIES}/not-a-uuid{suffix}"), 422, ["path", "delivery_id"]
        )


# Listing


async def test_filter_by_event(
    client: AsyncClient, admin_client: AsyncClient, app: FastAPI
) -> None:
    endpoint, _ = await setup_route(admin_client, destinations=2)
    first = await ingest(client, endpoint)
    second = await ingest(client, endpoint)

    listed = await ids(admin_client, event_id=first)

    assert sorted(listed) == sorted(str(row["id"]) for row in await deliveries_of(app, first))
    assert len(listed) == 2
    assert not set(listed) & {str(row["id"]) for row in await deliveries_of(app, second)}


async def test_filter_by_destination_and_status(
    client: AsyncClient, admin_client: AsyncClient, app: FastAPI
) -> None:
    endpoint, [d1, d2] = await setup_route(admin_client, destinations=2)
    e1 = await ingest(client, endpoint)
    # The second event only goes to d1.
    await admin_client.delete(f"{API}/endpoints/{endpoint['id']}/destinations/{d2['id']}")
    e2 = await ingest(client, endpoint)
    by_pair = {
        (str(row["event_id"]), str(row["destination_id"])): str(row["id"])
        for event_id in (e1, e2)
        for row in await deliveries_of(app, event_id)
    }
    await finish_delivery(app, by_pair[(e1, d1["id"])], "succeeded")
    await finish_delivery(app, by_pair[(e1, d2["id"])], "succeeded")
    await finish_delivery(app, by_pair[(e2, d1["id"])], "dead_letter")

    assert await ids(admin_client, destination_id=d1["id"], status="succeeded") == [
        by_pair[(e1, d1["id"])]
    ]
    assert await ids(admin_client, destination_id=d1["id"], status="dead_letter") == [
        by_pair[(e2, d1["id"])]
    ]
    assert await ids(admin_client, status="pending") == []


async def test_newest_first_and_pagination(
    client: AsyncClient, admin_client: AsyncClient, app: FastAPI
) -> None:
    endpoint, _ = await setup_route(admin_client, destinations=5)
    await ingest(client, endpoint)  # five deliveries sharing one `created_at`

    pages = await walk(admin_client, DELIVERIES, limit=2)

    assert [len(page) for page in pages] == [2, 2, 1]
    flat = [delivery_id for page in pages for delivery_id in page]
    assert len(set(flat)) == 5
    ordered = await fetch(app, "SELECT id FROM deliveries ORDER BY created_at DESC, id DESC")
    assert flat == [str(row["id"]) for row in ordered]


async def test_unknown_filter_target_is_empty(admin_client: AsyncClient) -> None:
    for name in ("event_id", "destination_id"):
        assert await ids(admin_client, **{name: UNKNOWN_ID}) == []


@pytest.mark.parametrize(
    ("name", "value"),
    [("status", "done"), ("event_id", "not-a-uuid"), ("destination_id", "not-a-uuid")],
)
async def test_invalid_filters(admin_client: AsyncClient, name: str, value: str) -> None:
    response = await admin_client.get(DELIVERIES, params={name: value})

    assert_problem(response, 422, ["query", name])


# Attempts


async def test_attempts_shape(client: AsyncClient, admin_client: AsyncClient, app: FastAPI) -> None:
    endpoint, _ = await setup_route(admin_client)
    [row] = await deliveries_of(app, await ingest(client, endpoint))
    await insert_attempt(app, str(row["id"]))

    response = await admin_client.get(f"{DELIVERIES}/{row['id']}/attempts")

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"items"}
    [attempt] = body["items"]
    assert set(attempt) == ATTEMPT_KEYS
    assert attempt["attempt_number"] == 1
    assert attempt["outcome"] == "success"
    assert attempt["http_status"] == 200
    assert attempt["delivery_id"] == str(row["id"])
    assert len(await attempts_of(app, row["id"])) == 1


async def test_pending_delivery_has_no_attempts(
    client: AsyncClient, admin_client: AsyncClient, app: FastAPI
) -> None:
    endpoint, _ = await setup_route(admin_client)
    [row] = await deliveries_of(app, await ingest(client, endpoint))

    response = await admin_client.get(f"{DELIVERIES}/{row['id']}/attempts")

    assert response.status_code == 200
    assert response.json() == {"items": []}


# Secrets and auth


async def test_destination_secrets_are_never_exposed(
    client: AsyncClient, admin_client: AsyncClient, app: FastAPI
) -> None:
    project_id = await create_project(admin_client)
    endpoint = await create_endpoint(admin_client, project_id)
    destination = await create_destination(
        admin_client,
        project_id,
        url="https://hooks.example.com/t/url-token-777",
        auth_header=auth(),
    )
    await link(admin_client, endpoint, destination)
    [row] = await deliveries_of(app, await ingest(client, endpoint))
    await insert_attempt(app, str(row["id"]))

    responses = [
        await admin_client.get(f"{DELIVERIES}/{row['id']}"),
        await admin_client.get(DELIVERIES),
        await admin_client.get(f"{DELIVERIES}/{row['id']}/attempts"),
    ]

    for response in responses:
        assert response.status_code == 200
        assert SECRET not in response.text
        assert "url-token-777" not in response.text


async def test_unauthenticated_requests_get_401(client: AsyncClient) -> None:
    for path in (DELIVERIES, f"{DELIVERIES}/{UNKNOWN_ID}", f"{DELIVERIES}/{UNKNOWN_ID}/attempts"):
        response = await client.get(path)
        assert_problem(response, 401)
        assert response.headers["www-authenticate"] == "Bearer"


# Cancel


def cancel_path(delivery_id: UUID | str) -> str:
    return f"{DELIVERIES}/{delivery_id}/cancel"


async def one_delivery(app: FastAPI, client: AsyncClient, admin: AsyncClient) -> UUID:
    endpoint, _ = await setup_route(admin)
    [row] = await deliveries_of(app, await ingest(client, endpoint))
    return row["id"]


async def claim(app: FastAPI, batch_size: int = 10) -> list[UUID]:
    async with app.state.sessionmaker() as session:
        batch = await claim_batch(session, batch_size, 60)
    return [job.delivery_id for job in batch.jobs]


async def schedule_retry(app: FastAPI, delivery_id: UUID) -> None:
    """Two failed attempts, the next one an hour away."""
    await execute(
        app,
        "UPDATE deliveries SET status = 'retry_scheduled', attempt_count = 2, "
        "last_error_code = 'http_503', next_attempt_at = now() + interval '1 hour' "
        "WHERE id = :id",
        id=delivery_id,
    )
    await execute(
        app,
        "INSERT INTO delivery_attempts (id, delivery_id, attempt_number, outcome, finished_at) "
        "SELECT gen_random_uuid(), :id, n, 'retryable_error', now() FROM generate_series(1, 2) n",
        id=delivery_id,
    )


async def test_cancel_a_pending_delivery(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    delivery_id = await one_delivery(app, client, admin_client)

    response = await admin_client.post(cancel_path(delivery_id))

    body = response.json()
    assert response.status_code == 200
    assert set(body) == DELIVERY_KEYS
    assert body["status"] == "cancelled"
    assert body["completed_at"] is not None
    assert body["attempt_count"] == 0
    assert body["lease_expires_at"] is None
    assert body["dead_letter_reason"] is None
    assert (await admin_client.get(f"{DELIVERIES}/{delivery_id}")).json() == body


async def test_cancel_a_scheduled_retry_keeps_its_history(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    delivery_id = await one_delivery(app, client, admin_client)
    await schedule_retry(app, delivery_id)

    response = await admin_client.post(cancel_path(delivery_id))

    body = response.json()
    assert response.status_code == 200
    assert (body["status"], body["attempt_count"]) == ("cancelled", 2)
    assert body["last_error_code"] == "http_503"
    attempts = await admin_client.get(f"{DELIVERIES}/{delivery_id}/attempts")
    assert len(attempts.json()["items"]) == 2


async def test_cancel_twice_changes_nothing(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    delivery_id = await one_delivery(app, client, admin_client)
    first = await admin_client.post(cancel_path(delivery_id))

    second = await admin_client.post(cancel_path(delivery_id))

    assert second.status_code == 200
    assert second.json() == first.json()


async def test_delivery_in_flight_cannot_be_cancelled(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    delivery_id = await one_delivery(app, client, admin_client)
    await claim(app)
    before = await delivery_row(app, delivery_id)

    response = await admin_client.post(cancel_path(delivery_id))

    body = response.json()
    assert response.status_code == 409
    assert response.headers["content-type"] == "application/problem+json"
    assert (body["title"], body["status"]) == ("Conflict", 409)
    assert "processing" in body["detail"]
    assert body["instance"] == cancel_path(delivery_id)
    assert await delivery_row(app, delivery_id) == before


@pytest.mark.parametrize("status", ["succeeded", "dead_letter"])
async def test_finished_delivery_cannot_be_cancelled(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient, status: str
) -> None:
    delivery_id = await one_delivery(app, client, admin_client)
    await finish_delivery(app, delivery_id, status)
    before = await delivery_row(app, delivery_id)

    response = await admin_client.post(cancel_path(delivery_id))

    assert response.status_code == 409
    assert status in response.json()["detail"]
    assert await delivery_row(app, delivery_id) == before


async def test_cancel_works_once_the_delivery_is_waiting_again(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    delivery_id = await one_delivery(app, client, admin_client)
    await claim(app)
    assert (await admin_client.post(cancel_path(delivery_id))).status_code == 409
    await execute(
        app,
        "UPDATE deliveries SET status = 'retry_scheduled', lease_expires_at = NULL WHERE id = :id",
        id=delivery_id,
    )

    response = await admin_client.post(cancel_path(delivery_id))

    assert response.status_code == 200
    assert response.json()["status"] == "cancelled"


async def test_cancel_unknown_and_malformed_ids(admin_client: AsyncClient) -> None:
    unknown = await admin_client.post(cancel_path(UNKNOWN_ID))
    malformed = await admin_client.post(cancel_path("not-a-uuid"))

    assert unknown.status_code == 404
    assert unknown.headers["content-type"] == "application/problem+json"
    assert malformed.status_code == 422
    assert malformed.json()["errors"][0]["loc"][-1] == "delivery_id"


async def test_cancel_needs_the_admin_key(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    delivery_id = await one_delivery(app, client, admin_client)
    # `admin_client` and `client` are separate: this one sends no key.
    response = await client.post(cancel_path(delivery_id))

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert (await delivery_row(app, delivery_id))["status"] == "pending"


async def test_cancel_responses_expose_no_destination_secrets(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint, _ = await setup_route(
        admin_client,
        url="https://hooks.example.com/t/url-token-777",
        auth_header={"name": "X-Hook-Key", "value": "dest-secret-123"},
    )
    [first] = await deliveries_of(app, await ingest(client, endpoint))
    [second] = await deliveries_of(app, await ingest(client, endpoint))
    await finish_delivery(app, second["id"], "succeeded")

    responses = [await admin_client.post(cancel_path(row["id"])) for row in (first, second)]

    assert [response.status_code for response in responses] == [200, 409]
    for response in responses:
        assert "dest-secret-123" not in response.text
        assert "url-token-777" not in response.text


@pytest.mark.parametrize("scheduled", [False, True])
async def test_cancelled_delivery_is_never_sent(
    app: FastAPI,
    client: AsyncClient,
    admin_client: AsyncClient,
    settings: Settings,
    scheduled: bool,
) -> None:
    """A scheduled retry that becomes due, and a paused delivery whose destination comes back."""
    endpoint, [destination] = await setup_route(admin_client)
    [row] = await deliveries_of(app, await ingest(client, endpoint))
    item = f"{API}/destinations/{destination['id']}"
    if scheduled:
        await schedule_retry(app, row["id"])
    else:
        await admin_client.patch(item, json={"status": "disabled"})
    assert (await admin_client.post(cancel_path(row["id"]))).status_code == 200
    await admin_client.patch(item, json={"status": "active"})
    await execute(app, "UPDATE deliveries SET next_attempt_at = now()")
    before = await attempts_of(app, row["id"])

    async def a_few_iterations() -> bool:
        await asyncio.sleep(0.3)
        return True

    with respx.mock(assert_all_called=False) as router:
        route = router.route().respond(200)
        await run_worker(
            settings.model_copy(update={"worker_poll_interval_seconds": 0.05}), a_few_iterations
        )

    assert route.call_count == 0
    assert (await delivery_row(app, row["id"]))["status"] == "cancelled"
    assert await attempts_of(app, row["id"]) == before


async def test_cancel_waits_for_a_claim_in_progress(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    delivery_id = await one_delivery(app, client, admin_client)
    async with app.state.sessionmaker() as worker:
        await claim_in_transaction(worker, 10, 60)  # uncommitted: the row stays locked
        request = asyncio.create_task(admin_client.post(cancel_path(delivery_id)))
        done, _ = await asyncio.wait({request}, timeout=0.5)
        assert not done
        await worker.commit()

    response = await asyncio.wait_for(request, timeout=5)

    assert response.status_code == 409
    assert (await delivery_row(app, delivery_id))["status"] == "processing"


async def test_cancel_races_with_claims(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint, _ = await setup_route(admin_client)
    for _ in range(20):
        await ingest(client, endpoint)
    ids = [row["id"] for row in await fetch(app, "SELECT id FROM deliveries")]

    async def claimer() -> list[UUID]:
        claimed: list[UUID] = []
        while jobs := await claim(app, 3):
            claimed += jobs
        return claimed

    async def canceller(delivery_id: UUID) -> int:
        return (await admin_client.post(cancel_path(delivery_id))).status_code

    first, second, *status_codes = await asyncio.gather(
        claimer(), claimer(), *(canceller(delivery_id) for delivery_id in ids)
    )

    # A claimer may stop while a cancel holds a row: drain whatever is left.
    claimed = [*first, *second, *await claimer()]
    assert len(claimed) == len(set(claimed))
    for delivery_id, status_code in zip(ids, status_codes, strict=True):
        row = await delivery_row(app, delivery_id)
        attempts = await attempts_of(app, delivery_id)
        if status_code == 200:
            assert (row["status"], len(attempts)) == ("cancelled", 0)
            assert delivery_id not in claimed
        else:
            assert status_code == 409
            assert (row["status"], len(attempts)) == ("processing", 1)
            assert delivery_id in claimed
