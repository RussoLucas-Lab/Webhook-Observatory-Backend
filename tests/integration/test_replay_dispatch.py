"""A replay going through the real worker: same bytes, new identity, same rules as any delivery."""

import asyncio
import logging
from typing import Any

import httpx
import pytest
import respx
from fastapi import FastAPI
from httpx import AsyncClient

from app.config import Settings
from app.worker.__main__ import run
from tests.integration.delivery_helpers import (
    API,
    DESTINATION_URL,
    attempts_of,
    deliveries_of,
    delivery_row,
    execute,
    fetch,
    finish_delivery,
    ingest,
    setup_route,
)
from tests.integration.worker_helpers import drain, run_worker

pytestmark = pytest.mark.usefixtures("fake_dns")


@pytest.fixture
def worker_settings(settings: Settings) -> Settings:
    return settings.model_copy(
        update={"worker_poll_interval_seconds": 0.05, "worker_batch_size": 10}
    )


@pytest.fixture
def fast_retries(worker_settings: Settings) -> Settings:
    return worker_settings.model_copy(update={"retry_base_delay_seconds": 0.05})


async def settle(app: FastAPI, settings: Settings) -> None:
    """Run the worker until every delivery reaches a terminal state."""

    async def done() -> bool:
        return not await fetch(app, "SELECT id FROM deliveries WHERE completed_at IS NULL")

    await run_worker(settings, done)


async def a_few_iterations() -> bool:
    await asyncio.sleep(0.3)
    return True


async def replay(admin: AsyncClient, event_id: str, destination_id: str) -> dict[str, Any]:
    response = await admin.post(
        f"{API}/events/{event_id}/replay", json={"destination_id": destination_id}
    )
    assert response.status_code == 201, response.text
    return response.json()


async def delivered_event(
    app: FastAPI,
    client: AsyncClient,
    admin: AsyncClient,
    body: bytes = b"{}",
    headers: dict[str, str] | None = None,
    **destination_body: Any,
) -> tuple[str, dict[str, Any], str]:
    """An event whose automatic delivery is already `succeeded`, so the worker sends only
    replays: (event id, destination, earlier delivery id).
    """
    endpoint, [destination] = await setup_route(admin, **destination_body)
    event_id = await ingest(client, endpoint, body, **(headers or {}))
    [row] = await deliveries_of(app, event_id)
    await finish_delivery(app, row["id"], "succeeded")
    return event_id, destination, str(row["id"])


async def test_fail_fix_the_destination_replay_succeed(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient, fast_retries: Settings
) -> None:
    broken_url = "https://hooks.example.com/broken"
    fixed_url = "https://hooks.example.com/fixed"
    endpoint, [destination] = await setup_route(admin_client, url=broken_url, max_attempts=3)
    event_id = await ingest(client, endpoint)

    with respx.mock(assert_all_called=False) as router:
        broken = router.post(broken_url).respond(500)
        fixed = router.post(fixed_url).respond(200)
        await settle(app, fast_retries)
        [original] = await deliveries_of(app, event_id)
        item = f"{API}/deliveries/{original['id']}"
        before = (await admin_client.get(item)).json()
        attempts_before = (await admin_client.get(f"{item}/attempts")).json()
        assert (before["status"], before["attempt_count"]) == ("dead_letter", 3)
        assert before["dead_letter_reason"] == "max_attempts_exhausted"

        patched = await admin_client.patch(
            f"{API}/destinations/{destination['id']}", json={"url": fixed_url}
        )
        assert patched.status_code == 200
        created = await replay(admin_client, event_id, destination["id"])
        await settle(app, fast_retries)

    assert (broken.call_count, fixed.call_count) == (3, 1)  # nothing new to the old URL
    row = await delivery_row(app, created["id"])
    assert (row["status"], row["attempt_count"]) == ("succeeded", 1)
    [attempt] = await attempts_of(app, created["id"])
    assert (attempt["outcome"], attempt["http_status"]) == ("success", 200)
    assert (await admin_client.get(item)).json() == before
    assert (await admin_client.get(f"{item}/attempts")).json() == attempts_before


async def test_original_bytes_with_a_new_idempotency_key(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient, worker_settings: Settings
) -> None:
    sent = b'{ "b":1,  "a" :2 }'
    event_id, destination, original_id = await delivered_event(
        app,
        client,
        admin_client,
        sent,
        {
            "Content-Type": "application/json",
            "X-Request-Id": "req_42",
            "Authorization": "Bearer abc123",
        },
    )
    created = await replay(admin_client, event_id, destination["id"])

    with respx.mock:
        route = respx.post(DESTINATION_URL).respond(200)
        await drain(app, worker_settings)

    request = route.calls.last.request
    assert route.call_count == 1
    assert request.content == sent
    assert request.headers["content-type"] == "application/json"
    assert request.headers["idempotency-key"] == created["id"] != original_id
    assert request.headers["x-webhook-observatory-delivery-id"] == created["id"]
    assert request.headers["x-webhook-observatory-event-id"] == event_id
    assert request.headers["x-webhook-observatory-attempt"] == "1"
    assert "x-request-id" not in request.headers
    assert "authorization" not in request.headers


async def test_binary_body_without_content_type(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient, worker_settings: Settings
) -> None:
    sent = bytes.fromhex("00fffe800a")
    event_id, destination, _ = await delivered_event(app, client, admin_client, sent)
    await replay(admin_client, event_id, destination["id"])

    with respx.mock:
        route = respx.post(DESTINATION_URL).respond(200)
        await drain(app, worker_settings)

    request = route.calls.last.request
    assert request.content == sent
    assert "content-type" not in request.headers


async def test_the_replay_request_does_not_contact_the_destination(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient, fake_dns: list[str]
) -> None:
    event_id, destination, _ = await delivered_event(app, client, admin_client)
    fake_dns.clear()

    with respx.mock(assert_all_called=False) as router:
        route = router.route(host="hooks.example.com").respond(200)
        created = await replay(admin_client, event_id, destination["id"])

    assert route.call_count == 0
    assert fake_dns == []
    assert (await delivery_row(app, created["id"]))["status"] == "pending"


async def test_destination_url_that_became_unsafe(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient, worker_settings: Settings
) -> None:
    event_id, destination, _ = await delivered_event(app, client, admin_client)
    # Written directly: the API would refuse it. It stands for DNS changing after the save.
    await execute(app, "UPDATE destinations SET url = 'https://internal.example.com/x'")
    created = await replay(admin_client, event_id, destination["id"])

    with respx.mock(assert_all_called=False) as router:
        route = router.route().respond(200)
        await drain(app, worker_settings)

    row = await delivery_row(app, created["id"])
    assert route.call_count == 0
    assert (row["status"], row["dead_letter_reason"]) == ("dead_letter", "destination_rejected")


async def test_failing_replay_is_retried_and_dead_lettered(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient, fast_retries: Settings
) -> None:
    event_id, destination, _ = await delivered_event(app, client, admin_client, max_attempts=2)
    created = await replay(admin_client, event_id, destination["id"])

    with respx.mock:
        route = respx.post(DESTINATION_URL).respond(503)
        await settle(app, fast_retries)

    first, second = (call.request for call in route.calls)
    assert first.headers["idempotency-key"] == second.headers["idempotency-key"] == created["id"]
    assert [call.headers["x-webhook-observatory-attempt"] for call in (first, second)] == ["1", "2"]
    row = await delivery_row(app, created["id"])
    assert (row["status"], row["attempt_count"]) == ("dead_letter", 2)
    assert row["dead_letter_reason"] == "max_attempts_exhausted"


async def test_each_replay_has_its_own_idempotency_key(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient, worker_settings: Settings
) -> None:
    event_id, destination, _ = await delivered_event(app, client, admin_client)
    ids = {(await replay(admin_client, event_id, destination["id"]))["id"] for _ in range(2)}

    with respx.mock:
        route = respx.post(DESTINATION_URL).respond(200)
        await drain(app, worker_settings)

    requests = [call.request for call in route.calls]
    assert len(requests) == 2
    assert {request.headers["idempotency-key"] for request in requests} == ids
    assert {request.headers["x-webhook-observatory-event-id"] for request in requests} == {event_id}
    rows = await deliveries_of(app, event_id)
    assert [row["status"] for row in rows if row["is_replay"]] == ["succeeded", "succeeded"]


async def test_replay_while_an_earlier_delivery_is_in_flight(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient, worker_settings: Settings
) -> None:
    endpoint, [destination] = await setup_route(admin_client)
    event_id = await ingest(client, endpoint)
    [original] = await deliveries_of(app, event_id)
    in_flight, release = asyncio.Event(), asyncio.Event()

    async def held(request: httpx.Request) -> httpx.Response:
        in_flight.set()
        await release.wait()
        return httpx.Response(200)

    stop = asyncio.Event()
    with respx.mock:
        respx.post(DESTINATION_URL).mock(side_effect=held)
        task = asyncio.create_task(run(worker_settings, stop))
        try:
            await asyncio.wait_for(in_flight.wait(), timeout=5)
            await replay(admin_client, event_id, destination["id"])
            assert (await delivery_row(app, original["id"]))["status"] == "processing"
        finally:
            stop.set()
            release.set()
            await asyncio.wait_for(task, timeout=10)

    assert (await delivery_row(app, original["id"]))["status"] == "succeeded"
    [attempt] = await attempts_of(app, original["id"])
    assert attempt["outcome"] == "success"


async def test_a_pending_replay_can_be_cancelled(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient, worker_settings: Settings
) -> None:
    event_id, destination, _ = await delivered_event(app, client, admin_client)
    created = await replay(admin_client, event_id, destination["id"])

    response = await admin_client.post(f"{API}/deliveries/{created['id']}/cancel")

    assert response.status_code == 200, response.text
    assert (response.json()["status"], response.json()["is_replay"]) == ("cancelled", True)
    with respx.mock(assert_all_called=False) as router:
        route = router.route().respond(200)
        await run_worker(worker_settings, a_few_iterations)
    assert route.call_count == 0


async def test_replay_pauses_while_its_destination_is_disabled(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient, worker_settings: Settings
) -> None:
    event_id, destination, _ = await delivered_event(app, client, admin_client)
    created = await replay(admin_client, event_id, destination["id"])
    item = f"{API}/destinations/{destination['id']}"
    await admin_client.patch(item, json={"status": "disabled"})

    with respx.mock(assert_all_called=False) as router:
        route = router.post(DESTINATION_URL).respond(200)
        await run_worker(worker_settings, a_few_iterations)
        assert route.call_count == 0
        assert (await delivery_row(app, created["id"]))["status"] == "pending"
        assert await attempts_of(app, created["id"]) == []

        await admin_client.patch(item, json={"status": "active"})
        await drain(app, worker_settings)

    assert route.call_count == 1
    assert (await delivery_row(app, created["id"]))["status"] == "succeeded"


async def test_replay_logs_hold_no_secrets(
    app: FastAPI,
    client: AsyncClient,
    admin_client: AsyncClient,
    worker_settings: Settings,
    caplog: pytest.LogCaptureFixture,
) -> None:
    url = "https://hooks.example.com/t/url-token-777"
    event_id, destination, _ = await delivered_event(
        app,
        client,
        admin_client,
        b"payload-marker-555",
        url=url,
        auth_header={"name": "X-Hook-Key", "value": "dest-secret-123"},
    )
    caplog.set_level(logging.DEBUG)

    with respx.mock:
        respx.post(url).respond(200)
        await replay(admin_client, event_id, destination["id"])
        await drain(app, worker_settings)

    assert "delivery.replay_created" in caplog.text
    assert "delivery.succeeded" in caplog.text
    # Attributes too: values passed in `extra=` are not part of `caplog.text`.
    logged = "\n".join(f"{r.getMessage()} {r.__dict__}" for r in caplog.records)
    for secret in ("dest-secret-123", "url-token-777", "payload-marker-555"):
        assert secret not in logged
