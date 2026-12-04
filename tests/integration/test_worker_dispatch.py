"""The worker end to end: ingest, claim, send to a mocked destination, record the result."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

import httpx
import pytest
import respx
from cryptography.fernet import Fernet
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from app.config import Settings
from app.worker import __main__ as worker_main
from app.worker.__main__ import run
from tests.integration.delivery_helpers import (
    API,
    DESTINATION_URL,
    attempts_of,
    create_destination,
    create_endpoint,
    create_project,
    fetch,
    ingest,
    link,
    setup_route,
)

pytestmark = pytest.mark.usefixtures("fake_dns")


@pytest.fixture
def worker_settings(settings: Settings) -> Settings:
    return settings.model_copy(
        update={"worker_poll_interval_seconds": 0.05, "worker_batch_size": 10}
    )


async def unfinished(app: FastAPI) -> int:
    [row] = await fetch(
        app, "SELECT count(*) AS n FROM deliveries WHERE status IN ('pending', 'processing')"
    )
    return int(row["n"])


async def run_worker(
    settings: Settings,
    done: Callable[[], Awaitable[bool]],
    deadline: float = 10,
) -> None:
    """Run the worker loop in-process until `done()` is true, then stop it like a signal would."""
    stop = asyncio.Event()
    task = asyncio.create_task(run(settings, stop))
    try:
        async with asyncio.timeout(deadline):
            while not await done():  # noqa: ASYNC110  (polling the database)
                await asyncio.sleep(0.02)
    finally:
        stop.set()
        await asyncio.wait_for(task, timeout=15)


async def drain(app: FastAPI, settings: Settings, deadline: float = 10) -> None:
    async def done() -> bool:
        return await unfinished(app) == 0

    await run_worker(settings, done, deadline)


async def only_delivery(app: FastAPI) -> dict[str, Any]:
    [row] = await fetch(app, "SELECT * FROM deliveries")
    return row


async def only_attempt(app: FastAPI, delivery_id: UUID) -> dict[str, Any]:
    [attempt] = await attempts_of(app, delivery_id)
    return attempt


# Success


@pytest.mark.parametrize(("status", "excerpt"), [(200, '{"ok":true}'), (204, "")])
async def test_delivery_succeeds(
    app: FastAPI,
    client: AsyncClient,
    admin_client: AsyncClient,
    worker_settings: Settings,
    status: int,
    excerpt: str,
) -> None:
    endpoint, _ = await setup_route(admin_client)
    await ingest(client, endpoint, b'{"event":1}', **{"Content-Type": "application/json"})

    with respx.mock:
        route = respx.post(DESTINATION_URL).respond(status, content=excerpt.encode())
        await drain(app, worker_settings)

    delivery = await only_delivery(app)
    assert route.call_count == 1
    assert delivery["status"] == "succeeded"
    assert delivery["attempt_count"] == 1
    assert delivery["completed_at"] is not None
    assert delivery["lease_expires_at"] is None
    assert delivery["last_error_code"] is None
    assert delivery["dead_letter_reason"] is None
    attempt = await only_attempt(app, delivery["id"])
    assert attempt["outcome"] == "success"
    assert attempt["http_status"] == status
    assert attempt["response_excerpt"] == excerpt
    assert attempt["duration_ms"] >= 0


# Failures


@pytest.mark.parametrize(
    ("status", "headers"),
    [(400, {}), (302, {"Location": "http://169.254.169.254/latest/meta-data/"})],
)
async def test_permanent_failures_are_dead_lettered(
    app: FastAPI,
    client: AsyncClient,
    admin_client: AsyncClient,
    worker_settings: Settings,
    status: int,
    headers: dict[str, str],
) -> None:
    endpoint, _ = await setup_route(admin_client)
    await ingest(client, endpoint)

    with respx.mock(assert_all_called=False) as router:
        router.post(DESTINATION_URL).respond(status, headers=headers)
        redirect_target = router.route(host="169.254.169.254").respond(200)
        await drain(app, worker_settings)

    delivery = await only_delivery(app)
    assert not redirect_target.called
    assert delivery["status"] == "dead_letter"
    assert delivery["dead_letter_reason"] == "non_retryable_response"
    assert delivery["last_error_code"] == f"http_{status}"
    assert delivery["completed_at"] is not None
    assert delivery["lease_expires_at"] is None
    assert (await only_attempt(app, delivery["id"]))["outcome"] == "permanent_error"


@pytest.mark.parametrize("status", [500, 429])
async def test_retryable_failures_are_dead_lettered_without_retry(
    app: FastAPI,
    client: AsyncClient,
    admin_client: AsyncClient,
    worker_settings: Settings,
    status: int,
) -> None:
    endpoint, _ = await setup_route(admin_client, max_attempts=5)
    await ingest(client, endpoint)

    with respx.mock:
        route = respx.post(DESTINATION_URL).respond(status)
        await drain(app, worker_settings)
        # Later iterations must not try again.
        await run_worker(worker_settings, _always_done)

    delivery = await only_delivery(app)
    assert route.call_count == 1
    assert delivery["status"] == "dead_letter"
    assert delivery["dead_letter_reason"] == "retries_not_enabled"
    assert delivery["attempt_count"] == 1
    assert delivery["max_attempts"] == 5
    assert delivery["last_error_code"] == f"http_{status}"
    assert (await only_attempt(app, delivery["id"]))["outcome"] == "retryable_error"


async def _always_done() -> bool:
    await asyncio.sleep(0.3)
    return True


async def test_timeout(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient, worker_settings: Settings
) -> None:
    endpoint, _ = await setup_route(admin_client, timeout_ms=1000)
    await ingest(client, endpoint)

    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(5)
        return httpx.Response(200)

    with respx.mock:
        respx.post(DESTINATION_URL).mock(side_effect=slow)
        await drain(app, worker_settings)

    delivery = await only_delivery(app)
    attempt = await only_attempt(app, delivery["id"])
    assert delivery["last_error_code"] == "timeout"
    assert attempt["outcome"] == "retryable_error"
    assert attempt["http_status"] is None
    assert 900 <= attempt["duration_ms"] < 3000


async def test_connection_refused_message_has_no_url(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient, worker_settings: Settings
) -> None:
    endpoint, _ = await setup_route(admin_client)
    await ingest(client, endpoint)

    with respx.mock:
        respx.post(DESTINATION_URL).mock(
            side_effect=httpx.ConnectError(f"refused {DESTINATION_URL}")
        )
        await drain(app, worker_settings)

    attempt = await only_attempt(app, (await only_delivery(app))["id"])
    assert attempt["error_code"] == "connect_error"
    assert attempt["response_excerpt"] is None
    assert "hooks.example.com" not in attempt["error_message"]


async def test_host_that_became_private_is_rejected(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient, worker_settings: Settings
) -> None:
    endpoint, _ = await setup_route(admin_client)
    await ingest(client, endpoint)
    async with app.state.engine.begin() as connection:
        await connection.execute(
            text("UPDATE destinations SET url = 'https://internal.example.com/x'")
        )

    with respx.mock(assert_all_called=False) as router:
        route = router.route().respond(200)
        await drain(app, worker_settings)

    delivery = await only_delivery(app)
    attempt = await only_attempt(app, delivery["id"])
    assert route.call_count == 0
    assert delivery["status"] == "dead_letter"
    assert delivery["dead_letter_reason"] == "destination_rejected"
    assert delivery["last_error_code"] == "url_rejected"
    assert attempt["outcome"] == "permanent_error"
    assert attempt["duration_ms"] is None
    assert "internal.example.com" not in attempt["error_message"]
    assert "10.1.2.3" not in attempt["error_message"]


async def test_unreadable_auth_header_is_rejected(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient, worker_settings: Settings
) -> None:
    endpoint, _ = await setup_route(
        admin_client, auth_header={"name": "X-Hook-Key", "value": "dest-secret-123"}
    )
    await ingest(client, endpoint)
    foreign = Fernet(Fernet.generate_key()).encrypt(b"dest-secret-123")
    async with app.state.engine.begin() as connection:
        await connection.execute(
            text("UPDATE destinations SET auth_header_value_encrypted = :token"), {"token": foreign}
        )

    with respx.mock(assert_all_called=False) as router:
        route = router.route().respond(200)
        await drain(app, worker_settings)

    delivery = await only_delivery(app)
    assert route.call_count == 0
    assert delivery["dead_letter_reason"] == "destination_rejected"
    assert delivery["last_error_code"] == "auth_header_unreadable"
    assert (await only_attempt(app, delivery["id"]))["outcome"] == "permanent_error"


async def test_current_url_is_used(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient, worker_settings: Settings
) -> None:
    endpoint, [destination] = await setup_route(admin_client, url="https://hooks.example.com/old")
    await ingest(client, endpoint)
    patched = await admin_client.patch(
        f"{API}/destinations/{destination['id']}", json={"url": "https://hooks.example.com/new"}
    )
    assert patched.status_code == 200

    with respx.mock(assert_all_called=False) as router:
        old = router.post("https://hooks.example.com/old").respond(200)
        new = router.post("https://hooks.example.com/new").respond(200)
        await drain(app, worker_settings)

    assert new.call_count == 1
    assert old.call_count == 0


# Loop behaviour


async def test_idle_worker_sends_nothing(app: FastAPI, worker_settings: Settings) -> None:
    with respx.mock(assert_all_called=False) as router:
        router.route().respond(200)
        await run_worker(worker_settings, _always_done)

        assert router.calls.call_count == 0


async def test_backlog_is_drained_without_waiting_for_the_poll_interval(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient, worker_settings: Settings
) -> None:
    endpoint, _ = await setup_route(admin_client)
    for _ in range(5):
        await ingest(client, endpoint)
    slow_poll = worker_settings.model_copy(
        update={"worker_batch_size": 2, "worker_poll_interval_seconds": 60}
    )

    with respx.mock:
        route = respx.post(DESTINATION_URL).respond(200)
        # Batches of 2, 2 and 1: the last one is short, so the worker then waits 60 s. The
        # first two must not.
        await drain(app, slow_poll, deadline=10)

    assert route.call_count == 5


async def test_stop_waits_for_the_attempt_in_flight_and_claims_nothing_more(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient, worker_settings: Settings
) -> None:
    endpoint, _ = await setup_route(admin_client)
    await ingest(client, endpoint)
    await ingest(client, endpoint)
    one_at_a_time = worker_settings.model_copy(update={"worker_batch_size": 1})
    in_flight = asyncio.Event()

    async def slow(request: httpx.Request) -> httpx.Response:
        in_flight.set()
        await asyncio.sleep(1)
        return httpx.Response(200)

    stop = asyncio.Event()
    with respx.mock:
        respx.post(DESTINATION_URL).mock(side_effect=slow)
        task = asyncio.create_task(run(one_at_a_time, stop))
        await asyncio.wait_for(in_flight.wait(), timeout=5)

        stop.set()
        await asyncio.wait_for(task, timeout=10)

    statuses = sorted(row["status"] for row in await fetch(app, "SELECT status FROM deliveries"))
    assert statuses == ["pending", "succeeded"]
    [attempt] = await fetch(app, "SELECT outcome FROM delivery_attempts")
    assert attempt["outcome"] == "success"


async def test_claim_failure_is_survived(
    app: FastAPI,
    client: AsyncClient,
    admin_client: AsyncClient,
    worker_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    endpoint, _ = await setup_route(admin_client)
    await ingest(client, endpoint)
    real_claim = worker_main.claim_batch
    failures = [OperationalError("SELECT 1", None, Exception("database is down"))]

    async def flaky(*args: Any, **kwargs: Any) -> Any:
        if failures:
            raise failures.pop()
        return await real_claim(*args, **kwargs)

    monkeypatch.setattr(worker_main, "claim_batch", flaky)
    caplog.set_level(logging.WARNING, logger="app.worker")

    with respx.mock:
        respx.post(DESTINATION_URL).respond(200)
        await drain(app, worker_settings)

    assert "worker.claim_failed" in caplog.text
    assert "database is down" not in caplog.text
    assert (await only_delivery(app))["status"] == "succeeded"


async def test_logs_hold_no_secrets(
    app: FastAPI,
    client: AsyncClient,
    admin_client: AsyncClient,
    worker_settings: Settings,
    caplog: pytest.LogCaptureFixture,
) -> None:
    project_id = await create_project(admin_client)
    endpoint = await create_endpoint(admin_client, project_id)
    for name, timeout_ms in (("ok", 5000), ("fails", 5000), ("slow", 1000)):
        destination = await create_destination(
            admin_client,
            project_id,
            name=name,
            url=f"https://hooks.example.com/t/url-token-777/{name}",
            timeout_ms=timeout_ms,
            auth_header={"name": "X-Hook-Key", "value": "dest-secret-123"},
        )
        await link(admin_client, endpoint, destination)
    await ingest(client, endpoint, b"body-marker-555")
    caplog.set_level(logging.DEBUG)

    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(5)
        return httpx.Response(200)

    with respx.mock:
        base = "https://hooks.example.com/t/url-token-777"
        respx.post(f"{base}/ok").respond(200, content=b"fine")
        respx.post(f"{base}/fails").respond(500, content=b"broken")
        respx.post(f"{base}/slow").mock(side_effect=slow)
        await drain(app, worker_settings)

    assert "delivery.succeeded" in caplog.text
    assert "delivery.dead_lettered" in caplog.text
    for secret in ("dest-secret-123", "url-token-777", "body-marker-555", "broken"):
        assert secret not in caplog.text
