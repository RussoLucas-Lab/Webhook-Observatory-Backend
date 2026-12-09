"""Nothing from a webhook reaches the metrics, and the labels are a closed set. Scenarios of the
"Metrics never carry identifiers, URLs or payload data" requirement of the `metrics` capability."""

import socket
from contextlib import closing

import httpx
import pytest
import respx
from fastapi import FastAPI
from httpx import AsyncClient
from prometheus_client.parser import text_string_to_metric_families

from app.config import Settings
from app.metrics.definitions import ATTEMPT_OUTCOMES, INGEST_RESULTS
from tests.integration.delivery_helpers import (
    create_destination,
    create_endpoint,
    create_project,
    fetch,
    link,
)
from tests.integration.test_ingest import small_limit, url  # noqa: F401  (fixture)
from tests.integration.test_ingest_dedup import dedup_endpoint, send
from tests.integration.test_ingest_signatures import WRONG, signed_endpoint
from tests.integration.worker_helpers import run_worker, unfinished

pytestmark = pytest.mark.usefixtures("fake_dns")

DESTINATION_HOST = "hooks.example.com"
DESTINATION = f"https://{DESTINATION_HOST}/path?key=url-marker-777"
AUTH_VALUE = "Bearer dest-secret-888"


@pytest.fixture
def worker_settings(settings: Settings) -> Settings:
    with closing(socket.socket()) as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    return settings.model_copy(
        update={
            "worker_poll_interval_seconds": 0.05,
            "worker_metrics_port": port,
            "max_ingest_body_bytes": 4096,
        }
    )


async def scrape_both(
    admin: AsyncClient, app: FastAPI, settings: Settings, destination_status: int = 200
) -> tuple[str, str]:
    """Run the worker until every delivery is done, and read both endpoints while it still runs."""
    bodies: list[str] = []

    async def done() -> bool:
        # Nothing left to claim: a delivery waiting for a retry does not count.
        if await unfinished(app):
            return False
        async with httpx.AsyncClient() as http:
            bodies.append(
                (await http.get(f"http://127.0.0.1:{settings.worker_metrics_port}/metrics")).text
            )
        return True

    with respx.mock(assert_all_called=False) as router:
        # The scrape itself goes to the real worker port, not through the mock.
        router.route(host="127.0.0.1").pass_through()
        router.route().respond(destination_status)
        await run_worker(settings, done)
    api = (await admin.get("/metrics")).text
    return api, bodies[0]


async def test_nothing_sensitive_in_the_metrics(
    app: FastAPI,
    client: AsyncClient,
    admin_client: AsyncClient,
    worker_settings: Settings,
) -> None:
    project_id = await create_project(admin_client)
    endpoint = await create_endpoint(admin_client, project_id)
    destination = await create_destination(
        admin_client,
        project_id,
        url=DESTINATION,
        auth_header={"name": "Authorization", "value": AUTH_VALUE},
    )
    await link(admin_client, endpoint, destination)
    response = await client.post(
        f"/ingest/{endpoint['token']}?q=query-marker-111",
        content=b"payload-marker-555",
        headers={"X-Event-Id": "provider-id-999"},
    )
    assert response.status_code == 202
    event_id = response.json()["event_id"]
    [delivery] = await fetch(app, "SELECT id FROM deliveries")

    api, worker = await scrape_both(admin_client, app, worker_settings)

    for body in (api, worker):
        for marker in (
            endpoint["token"],
            "url-marker-777",
            DESTINATION_HOST,
            "dest-secret-888",
            "payload-marker-555",
            "provider-id-999",
            "query-marker-111",
            event_id,
            str(delivery["id"]),
            destination["id"],
            endpoint["id"],
            project_id,
        ):
            assert marker not in body


# Labels are a closed set


def webhook_samples(body: str) -> list[tuple[str, dict[str, str], float]]:
    return [
        (sample.name, sample.labels, sample.value)
        for family in text_string_to_metric_families(body)
        for sample in family.samples
        if sample.name.startswith("webhook_")
    ]


async def test_labels_are_a_closed_set(
    app: FastAPI,
    client: AsyncClient,
    admin_client: AsyncClient,
    worker_settings: Settings,
    small_limit: None,  # noqa: F811
) -> None:
    # Requests of every result...
    plain = await create_endpoint(admin_client, await create_project(admin_client))
    signed = await signed_endpoint(admin_client)
    dedup = await dedup_endpoint(admin_client)
    destination_project = await create_project(admin_client)
    routed = await create_endpoint(admin_client, destination_project)
    await link(
        admin_client,
        routed,
        await create_destination(admin_client, destination_project, url=DESTINATION),
    )
    await client.post(f"/ingest/{routed['token']}", content=b"x")  # accepted, then delivered
    await send(client, dedup, "evt_1")
    await send(client, dedup, "evt_1")  # duplicate
    await client.post("/ingest/unknown-token-xyz", content=b"x")  # not_found
    await client.post(url(plain), content=b"x" * 8192)  # too_large
    await client.post(url(signed), headers={"X-Signature": f"sha256={WRONG}"})  # rejected
    # ... and attempts of the outcomes a worker can record.
    api, worker = await scrape_both(admin_client, app, worker_settings, destination_status=503)

    for body in (api, worker):
        samples = webhook_samples(body)
        assert samples
        for name, labels, _ in samples:
            assert set(labels) <= {"result", "outcome", "le"}, name
            if "result" in labels:
                assert labels["result"] in INGEST_RESULTS
            if "outcome" in labels:
                assert labels["outcome"] in ATTEMPT_OUTCOMES
    results = {labels["result"] for _, labels, _ in webhook_samples(api) if "result" in labels}
    assert results == set(INGEST_RESULTS)
    outcomes = {
        labels["outcome"] for _, labels, _ in webhook_samples(worker) if "outcome" in labels
    }
    assert outcomes == set(ATTEMPT_OUTCOMES)
