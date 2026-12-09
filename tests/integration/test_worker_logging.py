"""What the worker writes: the delivery context on every record of an attempt and the outcome
records. Assertions are on the JSON lines, as an operator reads them."""

import asyncio
import json
import logging
from collections.abc import Callable
from typing import Any

import httpx
import pytest
import respx
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.exc import OperationalError

from app.config import Settings
from app.logging_config import configure_logging
from app.worker import __main__ as worker_main
from app.worker.__main__ import run
from tests.integration.delivery_helpers import (
    DESTINATION_URL,
    deliveries_of,
    execute,
    fetch,
    ingest,
    setup_route,
)
from tests.integration.test_worker_recovery import abandoned_by_a_dead_worker
from tests.integration.worker_helpers import drain, run_worker

pytestmark = pytest.mark.usefixtures("fake_dns")

Capture = Callable[..., Any]

BASE_FIELDS = {"timestamp", "level", "service", "logger", "message"}
CONTEXT = ("delivery_id", "event_id", "attempt_number")
OUTCOMES = {
    "delivery.succeeded",
    "delivery.retry_scheduled",
    "delivery.dead_lettered",
    "delivery.lease_lost",
    "worker.finish_failed",
}


@pytest.fixture
def worker_settings(settings: Settings) -> Settings:
    return settings.model_copy(
        update={"worker_poll_interval_seconds": 0.05, "worker_batch_size": 10}
    )


@pytest.fixture
def fast_retries(worker_settings: Settings) -> Settings:
    return worker_settings.model_copy(update={"retry_base_delay_seconds": 0.05})


def worker_records(lines: Any) -> list[dict[str, Any]]:
    return [record for record in lines() if record["logger"] == "app.worker"]


def context_of(record: dict[str, Any]) -> tuple[Any, ...]:
    return tuple(record.get(name) for name in CONTEXT)


async def one_delivery(
    app: FastAPI,
    client: AsyncClient,
    admin: AsyncClient,
    **destination: Any,
) -> tuple[str, str]:
    """An accepted event with one delivery. Returns `(delivery_id, event_id)`."""
    endpoint, _ = await setup_route(admin, **destination)
    event_id = await ingest(client, endpoint)
    [delivery] = await deliveries_of(app, event_id)
    return str(delivery["id"]), event_id


async def settled(app: FastAPI, settings: Settings) -> None:
    """Run the worker until the delivery reaches a terminal state."""

    async def done() -> bool:
        return not await fetch(app, "SELECT id FROM deliveries WHERE completed_at IS NULL")

    await run_worker(settings, done)


def logged(lines: Any, message: str) -> Callable[[], Any]:
    async def done() -> bool:
        return bool(lines(message))

    return done


# The context and the outcome records


async def test_successful_attempt(
    app: FastAPI,
    client: AsyncClient,
    admin_client: AsyncClient,
    worker_settings: Settings,
    log_lines: Capture,
) -> None:
    delivery_id, event_id = await one_delivery(app, client, admin_client)
    lines = log_lines(logging.INFO, "worker")

    with respx.mock:
        respx.post(DESTINATION_URL).respond(200)
        await drain(app, worker_settings)

    claimed, succeeded = [r for r in worker_records(lines) if "delivery_id" in r]
    assert (claimed["message"], claimed["level"]) == ("delivery.claimed", "INFO")
    assert (succeeded["message"], succeeded["level"]) == ("delivery.succeeded", "INFO")
    assert context_of(claimed) == context_of(succeeded) == (delivery_id, event_id, 1)
    assert set(claimed) == BASE_FIELDS | set(CONTEXT)
    assert succeeded["http_status"] == 200
    assert isinstance(succeeded["duration_ms"], int)
    [row] = await deliveries_of(app, event_id)
    assert row["status"] == "succeeded"


async def test_retry_scheduled(
    app: FastAPI,
    client: AsyncClient,
    admin_client: AsyncClient,
    worker_settings: Settings,
    log_lines: Capture,
) -> None:
    delivery_id, event_id = await one_delivery(app, client, admin_client, max_attempts=5)
    lines = log_lines(logging.INFO, "worker")

    with respx.mock:
        respx.post(DESTINATION_URL).respond(503)
        await drain(app, worker_settings)

    [record] = lines("delivery.retry_scheduled")
    assert context_of(record) == (delivery_id, event_id, 1)
    assert (record["http_status"], record["error_code"]) == (503, "http_503")
    assert isinstance(record["delay_seconds"], float)


async def test_retry_scheduled_without_a_response(
    app: FastAPI,
    client: AsyncClient,
    admin_client: AsyncClient,
    worker_settings: Settings,
    log_lines: Capture,
) -> None:
    await one_delivery(app, client, admin_client, max_attempts=5, timeout_ms=1000)
    lines = log_lines(logging.INFO, "worker")

    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(5)
        return httpx.Response(200)

    with respx.mock:
        respx.post(DESTINATION_URL).mock(side_effect=slow)
        await drain(app, worker_settings)

    [record] = lines("delivery.retry_scheduled")
    assert record["error_code"] == "timeout"
    assert "http_status" not in record


async def test_dead_lettered_after_the_last_attempt(
    app: FastAPI,
    client: AsyncClient,
    admin_client: AsyncClient,
    fast_retries: Settings,
    log_lines: Capture,
) -> None:
    delivery_id, event_id = await one_delivery(app, client, admin_client, max_attempts=2)
    lines = log_lines(logging.INFO, "worker")

    with respx.mock:
        respx.post(DESTINATION_URL).respond(503)
        await settled(app, fast_retries)

    [record] = lines("delivery.dead_lettered")
    assert context_of(record) == (delivery_id, event_id, 2)
    assert record["reason"] == "max_attempts_exhausted"
    assert (record["error_code"], record["http_status"]) == ("http_503", 503)


async def test_later_attempts_carry_their_own_number(
    app: FastAPI,
    client: AsyncClient,
    admin_client: AsyncClient,
    fast_retries: Settings,
    log_lines: Capture,
) -> None:
    await one_delivery(app, client, admin_client)
    lines = log_lines(logging.INFO, "worker")

    with respx.mock:
        respx.post(DESTINATION_URL).mock(side_effect=[httpx.Response(503), httpx.Response(200)])
        await settled(app, fast_retries)

    # Exactly one claim and one outcome per attempt.
    attempts = [
        (r["message"], r["attempt_number"]) for r in worker_records(lines) if "delivery_id" in r
    ]
    assert attempts == [
        ("delivery.claimed", 1),
        ("delivery.retry_scheduled", 1),
        ("delivery.claimed", 2),
        ("delivery.succeeded", 2),
    ]


async def test_lost_claim(
    app: FastAPI,
    client: AsyncClient,
    admin_client: AsyncClient,
    worker_settings: Settings,
    log_lines: Capture,
) -> None:
    delivery_id, event_id = await one_delivery(app, client, admin_client)
    lines = log_lines(logging.INFO, "worker")

    async def taken_over(request: httpx.Request) -> httpx.Response:
        # Another claim took the delivery while this request was in flight.
        await execute(app, "UPDATE deliveries SET attempt_count = 2")
        return httpx.Response(200)

    with respx.mock:
        respx.post(DESTINATION_URL).mock(side_effect=taken_over)
        await run_worker(worker_settings, logged(lines, "delivery.lease_lost"))

    [record] = lines("delivery.lease_lost")
    assert record["level"] == "WARNING"
    assert context_of(record) == (delivery_id, event_id, 1)
    assert lines("delivery.succeeded") == []


async def test_result_could_not_be_recorded(
    app: FastAPI,
    client: AsyncClient,
    admin_client: AsyncClient,
    worker_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    log_lines: Capture,
) -> None:
    delivery_id, event_id = await one_delivery(app, client, admin_client)

    async def unreachable(*args: Any, **kwargs: Any) -> bool:
        raise OperationalError("UPDATE", None, Exception("database is down"))

    monkeypatch.setattr(worker_main, "finish", unreachable)
    lines = log_lines(logging.INFO, "worker")

    with respx.mock:
        respx.post(DESTINATION_URL).respond(200)
        await run_worker(worker_settings, logged(lines, "worker.finish_failed"))

    [record] = lines("worker.finish_failed")
    assert record["level"] == "WARNING"
    assert context_of(record) == (delivery_id, event_id, 1)
    assert lines("delivery.succeeded") == []
    assert "database is down" not in lines.text


@pytest.mark.parametrize(("max_attempts", "status"), [(5, "retry_scheduled"), (1, "dead_letter")])
async def test_expired_lease_recovered(
    app: FastAPI,
    client: AsyncClient,
    admin_client: AsyncClient,
    worker_settings: Settings,
    log_lines: Capture,
    max_attempts: int,
    status: str,
) -> None:
    [delivery_id] = await abandoned_by_a_dead_worker(
        app, client, admin_client, max_attempts=max_attempts
    )
    [row] = await fetch(app, "SELECT event_id FROM deliveries")
    lines = log_lines(logging.INFO, "worker")

    with respx.mock(assert_all_called=False) as router:
        router.post(DESTINATION_URL).respond(200)
        await run_worker(worker_settings, logged(lines, "delivery.lease_expired"))

    [record] = lines("delivery.lease_expired")
    assert record["level"] == "WARNING"
    assert context_of(record) == (str(delivery_id), str(row["event_id"]), 1)
    assert record["status"] == status


# Isolation


async def test_concurrent_deliveries_do_not_mix_context(
    app: FastAPI,
    client: AsyncClient,
    admin_client: AsyncClient,
    worker_settings: Settings,
    log_lines: Capture,
) -> None:
    endpoint, _ = await setup_route(admin_client)
    for index in range(10):
        await ingest(client, endpoint, str(index).encode())
    rows = await fetch(app, "SELECT id, event_id FROM deliveries")
    event_of = {str(row["id"]): str(row["event_id"]) for row in rows}
    lines = log_lines(logging.INFO, "worker")
    in_flight = 0
    most_in_flight = 0

    async def staggered(request: httpx.Request) -> httpx.Response:
        nonlocal in_flight, most_in_flight
        in_flight += 1
        most_in_flight = max(most_in_flight, in_flight)
        # The first claimed answers last, so attempts finish in another order than they start.
        await asyncio.sleep(0.05 + (9 - int(request.content)) * 0.03)
        in_flight -= 1
        return httpx.Response(200)

    with respx.mock:
        respx.post(DESTINATION_URL).mock(side_effect=staggered)
        await drain(app, worker_settings)

    # Otherwise the test would prove nothing.
    assert most_in_flight == 10
    succeeded = lines("delivery.succeeded")
    assert sorted(r["delivery_id"] for r in succeeded) == sorted(event_of)
    records = [r for r in worker_records(lines) if "delivery_id" in r]
    assert len(records) == 20
    assert all(r["event_id"] == event_of[r["delivery_id"]] for r in records)
    [stopping] = lines("worker.stopping")
    assert not set(CONTEXT) & set(stopping)


async def test_worker_records_share_the_event_id_but_not_the_request_id(
    app: FastAPI,
    client: AsyncClient,
    admin_client: AsyncClient,
    worker_settings: Settings,
    log_lines: Capture,
) -> None:
    endpoint, _ = await setup_route(admin_client)
    lines = log_lines(logging.DEBUG, "worker")
    event_id = await ingest(client, endpoint, **{"X-Request-ID": "req_42"})

    with respx.mock:
        respx.post(DESTINATION_URL).respond(200)
        await drain(app, worker_settings)

    [accepted] = lines("ingest.accepted")
    assert (accepted["request_id"], accepted["event_id"]) == ("req_42", event_id)
    records = worker_records(lines)
    assert not [r for r in records if "request_id" in r]
    assert {r["event_id"] for r in records if "event_id" in r} == {event_id}


# The process: output, failures, level


def unreachable(settings: Settings) -> Settings:
    return Settings(
        database_url="postgresql+asyncpg://u:p@127.0.0.1:1/db",
        worker_poll_interval_seconds=60,
        log_level=settings.log_level,
    )


async def test_output_of_a_started_and_stopped_worker(
    worker_settings: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    info = worker_settings.model_copy(update={"log_level": "INFO"})
    capsys.readouterr()
    configure_logging(info, "worker")
    stop = asyncio.Event()
    # The database is unreachable, so the claim fails once before the long poll wait.
    task = asyncio.create_task(run(unreachable(info), stop))
    await asyncio.sleep(0.3)
    stop.set()
    await asyncio.wait_for(task, timeout=5)

    output = capsys.readouterr()
    records = [json.loads(line) for line in output.out.splitlines()]
    assert output.err == ""
    assert {r["service"] for r in records} == {"worker"}
    messages = [r["message"] for r in records if r["logger"] == "app.worker"]
    assert messages == ["worker.started", "worker.claim_failed", "worker.stopping"]
    by_message = {r["message"]: r for r in records}
    assert by_message["worker.started"]["batch_size"] == 10
    assert by_message["worker.started"]["poll_interval_seconds"] == 60
    for message in ("worker.claim_failed", "worker.stopping"):
        assert set(by_message[message]) == BASE_FIELDS


async def test_bug_while_sending(
    app: FastAPI,
    client: AsyncClient,
    admin_client: AsyncClient,
    worker_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    log_lines: Capture,
) -> None:
    delivery_id, event_id = await one_delivery(app, client, admin_client)

    async def broken(*args: Any) -> None:
        raise RuntimeError("boom-internal-detail")

    monkeypatch.setattr(worker_main, "send", broken)
    lines = log_lines(logging.DEBUG, "worker")
    stop = asyncio.Event()
    task = asyncio.create_task(run(worker_settings, stop))
    async with asyncio.timeout(5):
        while not lines("delivery.send_failed"):  # noqa: ASYNC110
            await asyncio.sleep(0.02)
    # Several more polls: the loop survived.
    await asyncio.sleep(0.2)
    assert not task.done()
    stop.set()
    await asyncio.wait_for(task, timeout=5)

    [record] = lines("delivery.send_failed")
    assert (record["level"], record["error_type"]) == ("ERROR", "RuntimeError")
    assert context_of(record) == (delivery_id, event_id, 1)
    assert "exception" not in record
    assert "boom-internal-detail" not in lines.text


async def test_records_identify_work_by_ids_and_codes(
    app: FastAPI,
    client: AsyncClient,
    admin_client: AsyncClient,
    fast_retries: Settings,
    log_lines: Capture,
) -> None:
    delivery_id, _ = await one_delivery(app, client, admin_client, max_attempts=2)
    lines = log_lines(logging.DEBUG, "worker")

    with respx.mock:
        respx.post(DESTINATION_URL).respond(500, content=b"resp-marker-999")
        await settled(app, fast_retries)

    allowed = BASE_FIELDS | {
        "delivery_id",
        "event_id",
        "attempt_number",
        "http_status",
        "duration_ms",
        "error_code",
        "reason",
        "status",
        "delay_seconds",
        "error_type",
    }
    records = [r for r in lines() if r.get("delivery_id") == delivery_id]
    assert {r["message"] for r in records} == {
        "delivery.claimed",
        "delivery.retry_scheduled",
        "delivery.dead_lettered",
    }
    for record in records:
        assert set(record) <= allowed
        assert record["message"].replace("_", "").replace(".", "").isalpha()


async def test_destination_url_is_not_written_at_debug(
    app: FastAPI,
    client: AsyncClient,
    admin_client: AsyncClient,
    worker_settings: Settings,
    log_lines: Capture,
) -> None:
    destination_url = "https://hooks.example.com/t/url-token-777"
    await one_delivery(app, client, admin_client, url=destination_url)
    # As in a fresh process: the HTTP client loggers inherit the root level until configured.
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.NOTSET)
    configure_logging(worker_settings.model_copy(update={"log_level": "DEBUG"}), "worker")
    lines = log_lines(logging.DEBUG, "worker")

    with respx.mock:
        respx.post(destination_url).respond(200)
        await drain(app, worker_settings)

    assert lines("delivery.succeeded")
    assert "url-token-777" not in lines.text
