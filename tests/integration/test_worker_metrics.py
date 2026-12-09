"""`webhook_delivery_attempts_total`, `webhook_delivery_duration_seconds` and the worker's own
metrics endpoint: the worker scenarios of the `metrics` capability."""

import asyncio
import logging
import socket
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from typing import Any

import httpx
import pytest
import respx
from fastapi import FastAPI
from httpx import AsyncClient

from app.config import Settings
from app.worker import __main__ as worker_main
from tests.integration.delivery_helpers import (
    DESTINATION_URL,
    execute,
    fetch,
    ingest,
    setup_route,
)
from tests.integration.metrics_helpers import DELIVERY_COUNT, Delta, attempts
from tests.integration.test_worker_logging import logged
from tests.integration.test_worker_recovery import abandoned_by_a_dead_worker
from tests.integration.worker_helpers import drain, run_worker

pytestmark = pytest.mark.usefixtures("fake_dns")

Capture = Callable[..., Any]


@pytest.fixture
def worker_settings(settings: Settings) -> Settings:
    return settings.model_copy(
        update={"worker_poll_interval_seconds": 0.05, "worker_batch_size": 10}
    )


async def deliver(
    app: FastAPI,
    client: AsyncClient,
    admin: AsyncClient,
    settings: Settings,
    respond: Callable[[respx.Route], None],
    **destination: Any,
) -> None:
    """One event, one delivery, one attempt against a mocked destination."""
    endpoint, _ = await setup_route(admin, **destination)
    await ingest(client, endpoint)
    with respx.mock:
        respond(respx.post(DESTINATION_URL))
        await drain(app, settings)


# Every recorded attempt is counted with its outcome


async def test_successful_attempt(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient, worker_settings: Settings
) -> None:
    delta = Delta()

    await deliver(app, client, admin_client, worker_settings, lambda r: r.respond(200))

    assert delta.changes()[attempts("success")] == 1
    assert {s for s in delta.changes() if s[0] == "webhook_delivery_attempts_total"} == {
        attempts("success")
    }


async def test_retryable_and_permanent_failures(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient, worker_settings: Settings
) -> None:
    delta = Delta()

    await deliver(app, client, admin_client, worker_settings, lambda r: r.respond(503))
    await deliver(app, client, admin_client, worker_settings, lambda r: r.respond(400))

    assert delta.of(attempts("retryable_error")) == 1
    assert delta.of(attempts("permanent_error")) == 1
    assert delta.of(attempts("success")) == 0


async def test_timeout_is_a_retryable_error(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient, worker_settings: Settings
) -> None:
    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(5)
        return httpx.Response(200)

    delta = Delta()

    await deliver(
        app,
        client,
        admin_client,
        worker_settings,
        lambda r: r.mock(side_effect=slow),
        timeout_ms=1000,
    )

    assert delta.of(attempts("retryable_error")) == 1


async def test_recovered_lease_is_counted_as_abandoned(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient, worker_settings: Settings
) -> None:
    await abandoned_by_a_dead_worker(app, client, admin_client)
    delta = Delta()

    with respx.mock:
        respx.post(DESTINATION_URL).respond(200)
        await drain(app, worker_settings)

    # The dead worker's attempt, by whoever recovered it; and the new attempt, by its sender.
    assert delta.of(attempts("abandoned")) == 1
    assert delta.of(attempts("success")) == 1


async def test_lost_lease_is_not_counted(
    app: FastAPI,
    client: AsyncClient,
    admin_client: AsyncClient,
    worker_settings: Settings,
    log_lines: Capture,
) -> None:
    endpoint, _ = await setup_route(admin_client)
    await ingest(client, endpoint)
    lines = log_lines(logging.INFO, "worker")
    delta = Delta()

    async def taken_over(request: httpx.Request) -> httpx.Response:
        # Another claim took the delivery while this request was in flight.
        await execute(app, "UPDATE deliveries SET attempt_count = 2")
        return httpx.Response(200)

    with respx.mock:
        respx.post(DESTINATION_URL).mock(side_effect=taken_over)
        await run_worker(worker_settings, logged(lines, "delivery.lease_lost"))

    assert lines("delivery.lease_lost")
    for outcome in ("success", "retryable_error", "permanent_error"):
        assert delta.of(attempts(outcome)) == 0


# Destination response time is observed


async def test_answered_attempts_are_observed(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient, worker_settings: Settings
) -> None:
    delta = Delta()

    await deliver(app, client, admin_client, worker_settings, lambda r: r.respond(200))
    await deliver(app, client, admin_client, worker_settings, lambda r: r.respond(503))

    assert delta.of(DELIVERY_COUNT) == 2


async def test_attempt_that_sent_nothing_is_not_observed(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient, worker_settings: Settings
) -> None:
    endpoint, _ = await setup_route(admin_client)
    await ingest(client, endpoint)
    # `internal.example.com` resolves to a private address and `ALLOW_PRIVATE_DESTINATIONS` is off.
    await execute(app, "UPDATE destinations SET url = 'https://internal.example.com/x'")
    delta = Delta()

    with respx.mock(assert_all_called=False):
        await drain(app, worker_settings)

    assert delta.of(attempts("permanent_error")) == 1
    assert delta.of(DELIVERY_COUNT) == 0


# The worker exposes its own metrics


@contextmanager
def free_port() -> Iterator[int]:
    """A port nobody listens on, found by asking the system for one."""
    with closing(socket.socket()) as probe:
        probe.bind(("127.0.0.1", 0))
        yield probe.getsockname()[1]


async def test_worker_metrics_are_served(worker_settings: Settings) -> None:
    with free_port() as port:
        pass
    settings = worker_settings.model_copy(update={"worker_metrics_port": port})
    answers: list[httpx.Response] = []

    async def scraped() -> bool:
        try:
            async with httpx.AsyncClient() as http:
                answers.append(await http.get(f"http://127.0.0.1:{port}/metrics"))
        except httpx.TransportError:
            return False
        return True

    await run_worker(settings, scraped)

    [response] = answers
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain; version=")
    assert "# TYPE webhook_delivery_attempts_total counter" in response.text
    assert "# TYPE webhook_delivery_duration_seconds histogram" in response.text
    # The socket is closed after the worker stopped.
    with closing(socket.socket()) as probe:
        assert probe.connect_ex(("127.0.0.1", port)) != 0


async def test_worker_metrics_can_be_disabled(
    app: FastAPI,
    client: AsyncClient,
    admin_client: AsyncClient,
    worker_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def never(*args: object, **kwargs: object) -> None:
        raise AssertionError("the worker opened a port")

    monkeypatch.setattr(worker_main, "start_http_server", never)
    assert worker_settings.worker_metrics_port == 0

    await deliver(app, client, admin_client, worker_settings, lambda r: r.respond(200))

    [row] = await fetch(app, "SELECT status FROM deliveries")
    assert row["status"] == "succeeded"


async def test_busy_port_does_not_stop_deliveries(
    app: FastAPI,
    client: AsyncClient,
    admin_client: AsyncClient,
    worker_settings: Settings,
    log_lines: Capture,
) -> None:
    lines = log_lines(logging.INFO, "worker")
    with closing(socket.socket()) as holder:
        holder.bind(("0.0.0.0", 0))  # noqa: S104  (the worker binds every interface too)
        holder.listen()
        settings = worker_settings.model_copy(
            update={"worker_metrics_port": holder.getsockname()[1]}
        )

        await deliver(app, client, admin_client, settings, lambda r: r.respond(200))

    [record] = lines("worker.metrics_unavailable")
    assert record["level"] == "WARNING"
    assert isinstance(record["error_type"], str)
    [row] = await fetch(app, "SELECT status FROM deliveries")
    assert row["status"] == "succeeded"
