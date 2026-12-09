"""`GET /metrics` on the API: format, protection, gauges, and a database that fails."""

import asyncio
import logging
import time
from collections.abc import AsyncIterator
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from prometheus_client.parser import text_string_to_metric_families
from pydantic import SecretStr
from sqlalchemy.engine import make_url

from app.config import Settings
from app.main import create_app
from app.metrics import service
from app.worker.claim import claim_in_transaction
from tests.integration.delivery_helpers import (
    execute,
    fetch,
    finish_delivery,
    ingest,
    setup_route,
)
from tests.integration.metrics_helpers import snapshot
from tests.integration.test_health import TcpProxy, proxy  # noqa: F401  (fixture)

# Destinations are created through the API, which resolves their host.
pytestmark = pytest.mark.usefixtures("fake_dns")

FAMILY_TYPES = {
    "webhook_events_received_total": "counter",
    "webhook_ingest_duration_seconds": "histogram",
    "webhook_deliveries_due": "gauge",
    "webhook_deliveries_dead_letter": "gauge",
}


def gauge(body: str, name: str) -> float | None:
    """The value of a label-less gauge, or `None` when the body has no sample of it."""
    for family in text_string_to_metric_families(body):
        for sample in family.samples:
            if sample.name == name:
                return sample.value
    return None


async def scrape(admin: AsyncClient) -> str:
    response = await admin.get("/metrics")
    assert response.status_code == 200, response.text
    return response.text


# Format and protection


async def test_metrics_with_a_valid_key(admin_client: AsyncClient) -> None:
    response = await admin_client.get("/metrics")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain; version=")
    for name, kind in FAMILY_TYPES.items():
        base = name.removesuffix("_total")
        assert f"# TYPE {base} {kind}" in response.text or f"# TYPE {name} {kind}" in response.text
    assert "# TYPE webhook_events_received_total counter" in response.text


async def test_metrics_without_a_key(client: AsyncClient) -> None:
    response = await client.get("/metrics")

    assert response.status_code == 401
    assert response.headers["content-type"] == "application/problem+json"
    assert "webhook_" not in response.text
    assert "# TYPE" not in response.text


async def test_metrics_in_the_openapi_document(client: AsyncClient) -> None:
    paths = (await client.get("/openapi.json")).json()["paths"]

    operation = paths["/metrics"]["get"]
    assert {"AdminApiKey": []} in operation["security"]
    assert operation["tags"] == ["metrics"]
    assert list(operation["responses"]["401"]["content"]) == ["application/problem+json"]


async def test_a_freshly_built_app_shows_every_series(
    settings: Settings, migrated_database: None
) -> None:
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        key = settings.admin_api_key.get_secret_value()
        headers = {"Authorization": f"Bearer {key}"}
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as http:
            body = (await http.get("/metrics", headers=headers)).text

    results = {
        sample.labels["result"]
        for family in text_string_to_metric_families(body)
        for sample in family.samples
        if sample.name == "webhook_events_received_total"
    }
    assert results == {
        "accepted",
        "duplicate",
        "not_found",
        "too_large",
        "signature_rejected",
        "error",
    }


# Queue gauges


async def deliveries(app: FastAPI) -> list[dict[str, Any]]:
    return await fetch(app, "SELECT * FROM deliveries ORDER BY created_at, id")


async def test_due_deliveries_are_counted(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint, _ = await setup_route(admin_client)
    for _ in range(4):
        await ingest(client, endpoint)
    # A second route, whose destination is then disabled: its delivery is paused, not due.
    paused_endpoint, [paused_destination] = await setup_route(admin_client)
    await ingest(client, paused_endpoint)
    await execute(
        app,
        "UPDATE destinations SET status = 'disabled' WHERE id = :id",
        id=paused_destination["id"],
    )
    # One of the first four is waiting for a retry in an hour.
    [first, *_] = [
        d for d in await deliveries(app) if d["destination_id"] != paused_destination["id"]
    ]
    await execute(
        app,
        "UPDATE deliveries SET status = 'retry_scheduled', "
        "next_attempt_at = now() + interval '1 hour' WHERE id = :id",
        id=first["id"],
    )

    assert gauge(await scrape(admin_client), "webhook_deliveries_due") == 3


async def test_dead_lettered_deliveries_are_counted(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint, _ = await setup_route(admin_client)
    for _ in range(3):
        await ingest(client, endpoint)
    first, second, third = await deliveries(app)
    await finish_delivery(app, first["id"], "dead_letter")
    await finish_delivery(app, second["id"], "dead_letter")
    await finish_delivery(app, third["id"], "succeeded")

    body = await scrape(admin_client)

    assert gauge(body, "webhook_deliveries_dead_letter") == 2
    assert gauge(body, "webhook_deliveries_due") == 0


async def test_gauges_follow_the_database(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint, _ = await setup_route(admin_client)
    for _ in range(2):
        await ingest(client, endpoint)
    for row in await deliveries(app):
        await finish_delivery(app, row["id"], "dead_letter")
    assert gauge(await scrape(admin_client), "webhook_deliveries_dead_letter") == 2

    # What a replay does: back to `pending`, due now.
    [row, _] = await deliveries(app)
    await execute(
        app,
        "UPDATE deliveries SET status = 'pending', completed_at = NULL, "
        "dead_letter_reason = NULL, next_attempt_at = now() WHERE id = :id",
        id=row["id"],
    )

    body = await scrape(admin_client)
    assert gauge(body, "webhook_deliveries_dead_letter") == 1
    assert gauge(body, "webhook_deliveries_due") == 1


async def test_scrape_does_not_wait_for_a_locked_row(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint, _ = await setup_route(admin_client)
    await ingest(client, endpoint)

    async with app.state.engine.connect() as locker:
        # What a worker holds while it claims: the row is locked, and the transaction is open.
        await locker.exec_driver_sql("SELECT id FROM deliveries FOR UPDATE")
        async with asyncio.timeout(1):
            body = await scrape(admin_client)

    assert gauge(body, "webhook_deliveries_due") == 1


async def test_a_claim_in_progress_does_not_block_a_scrape(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint, _ = await setup_route(admin_client)
    await ingest(client, endpoint)

    async with app.state.sessionmaker() as session:
        batch = await claim_in_transaction(session, 10, 60)  # locks held, not committed
        assert len(batch.jobs) == 1
        async with asyncio.timeout(1):
            body = await scrape(admin_client)
        await session.commit()

    # The claim was not visible yet: the scrape saw the delivery as due, and did not wait.
    assert gauge(body, "webhook_deliveries_due") == 1
    # ... and a scrape after the commit sees the claim.
    assert gauge(await scrape(admin_client), "webhook_deliveries_due") == 0


# A database that fails


def settings_for(test_database_url: str, port: int, **update: Any) -> Settings:
    url = make_url(test_database_url).set(host="127.0.0.1", port=port)
    return Settings(
        app_env="test",
        database_url=SecretStr(url.render_as_string(hide_password=False)),
        worker_metrics_port=0,
        **update,
    )


@pytest.fixture
async def admin_through_proxy(
    proxy: TcpProxy,  # noqa: F811
    test_database_url: str,
    migrated_database: None,
) -> AsyncIterator[AsyncClient]:
    settings = settings_for(test_database_url, proxy.port)
    app = create_app(settings)
    key = settings.admin_api_key.get_secret_value()
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(
            transport=transport, base_url="http://test", headers={"Authorization": f"Bearer {key}"}
        ) as http:
            yield http


async def test_unreachable_database_does_not_fail_the_scrape(
    admin_through_proxy: AsyncClient,
    proxy: TcpProxy,  # noqa: F811
    test_database_url: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    assert gauge(await scrape(admin_through_proxy), "webhook_deliveries_due") is not None
    caplog.clear()
    await proxy.stop()

    response = await admin_through_proxy.get("/metrics")

    assert response.status_code == 200
    assert "webhook_events_received_total" in response.text
    assert gauge(response.text, "webhook_deliveries_due") is None
    assert gauge(response.text, "webhook_deliveries_dead_letter") is None
    [record] = [r for r in caplog.records if r.getMessage() == "metrics.database_unavailable"]
    assert record.levelno == logging.WARNING
    assert isinstance(record.error_type, str)
    url = make_url(test_database_url)
    for secret in (url.username, url.password, str(proxy.port)):
        assert secret
        assert secret not in response.text
        assert secret not in caplog.text


async def test_slow_database_does_not_hold_the_scrape(
    app: FastAPI,
    admin_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from sqlalchemy import text

    app.state.settings = app.state.settings.model_copy(update={"health_db_timeout_seconds": 1})
    monkeypatch.setattr(
        service,
        "_QUEUE_COUNTS",
        text("SELECT pg_sleep(5), 0 AS due, 0 AS dead_letter"),
    )
    caplog.set_level(logging.INFO)

    started = time.perf_counter()
    response = await admin_client.get("/metrics")
    elapsed = time.perf_counter() - started

    assert response.status_code == 200
    assert 0.9 <= elapsed < 2.5
    assert gauge(response.text, "webhook_deliveries_due") is None
    [record] = [r for r in caplog.records if r.getMessage() == "metrics.database_unavailable"]
    assert record.error_type == "TimeoutError"


def test_snapshot_helper_only_reads_webhook_series() -> None:
    assert all(name.startswith("webhook_") for name, _ in snapshot())
