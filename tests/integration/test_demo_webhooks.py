"""Demo webhooks, receivers and limits through the API. Scenarios of `demo-mode`."""

import functools
import logging
from collections.abc import AsyncIterator, Callable

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.config import Settings
from app.demo.limits import FixedWindowLimiter
from app.demo.scenarios import SCENARIOS, DemoScenario
from app.demo.service import HOURLY_CAP
from app.main import create_app
from tests.conftest import LogLines
from tests.integration.delivery_helpers import (
    API,
    attempts_of,
    count_rows,
    deliveries_of,
    execute,
)
from tests.integration.demo_helpers import READONLY_KEY, demo_settings, run_seed
from tests.integration.server_helpers import served_app
from tests.integration.worker_helpers import run_worker

WEBHOOKS = "/demo/webhooks"


@pytest.fixture
def demo(settings: Settings) -> Settings:
    return demo_settings(settings)


@pytest.fixture
async def demo_app(app: FastAPI, demo: Settings) -> AsyncIterator[FastAPI]:
    """A demo-mode application on the same database. `app` truncates it afterwards."""
    application = create_app(demo)
    async with application.router.lifespan_context(application):
        yield application


@pytest.fixture
async def seeded(demo_app: FastAPI, demo: Settings) -> FastAPI:
    await run_seed(demo_app, demo)
    return demo_app


def visitor(app: FastAPI, address: str = "198.51.100.1") -> AsyncClient:
    transport = ASGITransport(app=app, client=(address, 50000))
    return AsyncClient(transport=transport, base_url="http://test")


@pytest.mark.parametrize("scenario", list(DemoScenario))
async def test_trigger_queues_a_delivery(seeded: FastAPI, scenario: DemoScenario) -> None:
    async with visitor(seeded) as client:
        response = await client.post(WEBHOOKS, json={"scenario": scenario})

    assert response.status_code == 202, response.text
    assert response.json()["scenario"] == scenario
    [delivery] = await deliveries_of(seeded, response.json()["event_id"])
    assert delivery["status"] == "pending"
    assert delivery["destination_id"] == SCENARIOS[scenario].destination_id


@pytest.mark.parametrize(
    ("scenario", "status", "attempts", "reason"),
    [
        ("success", "succeeded", 1, None),
        ("recovers", "succeeded", 3, None),
        ("dead_letter", "dead_letter", 3, "max_attempts_exhausted"),
    ],
)
async def test_scenario_end_to_end(
    app: FastAPI,
    settings: Settings,
    capsys: pytest.CaptureFixture[str],
    scenario: str,
    status: str,
    attempts: int,
    reason: str | None,
) -> None:
    """A real server and the real worker: the delivery goes over HTTP to the receiver."""
    demo = demo_settings(
        settings,
        allow_private_destinations=True,
        retry_base_delay_seconds=0.05,
        worker_poll_interval_seconds=0.02,
        retention_days=0,
    )
    async with served_app(demo, capsys, log_config=None) as server:
        port = int(server.url.rsplit(":", 1)[1])
        demo = demo.model_copy(
            update={
                "public_base_url": server.url,
                "allowed_destination_ports": frozenset({port}),
            }
        )
        await run_seed(app, demo)
        async with AsyncClient(base_url=server.url, trust_env=False) as client:
            response = await client.post(WEBHOOKS, json={"scenario": scenario})
        assert response.status_code == 202, response.text
        event_id = response.json()["event_id"]

        async def finished() -> bool:
            [delivery] = await deliveries_of(app, event_id)
            return delivery["status"] in ("succeeded", "dead_letter")

        await run_worker(demo, finished, deadline=20)

    [delivery] = await deliveries_of(app, event_id)
    assert delivery["status"] == status
    assert delivery["attempt_count"] == attempts
    assert delivery["dead_letter_reason"] == reason
    assert len(await attempts_of(app, delivery["id"])) == attempts


@pytest.mark.parametrize(
    "body",
    [{}, {"scenario": "other"}, {"scenario": "success", "body": "hello"}],
)
async def test_invalid_requests_store_nothing(seeded: FastAPI, body: dict[str, str]) -> None:
    before = await count_rows(seeded, "events")

    async with visitor(seeded) as client:
        response = await client.post(WEBHOOKS, json=body)

    assert response.status_code == 422
    assert response.headers["content-type"] == "application/problem+json"
    assert await count_rows(seeded, "events") == before


async def test_oversized_body(seeded: FastAPI) -> None:
    async with visitor(seeded) as client:
        response = await client.post(WEBHOOKS, content=b"x" * 70_000)

    assert response.status_code == 413


async def test_nothing_about_the_visitor_is_stored(
    seeded: FastAPI, log_lines: Callable[..., LogLines]
) -> None:
    lines = log_lines(logging.DEBUG)
    async with visitor(seeded, "203.0.113.77") as client:
        response = await client.post(
            f"{WEBHOOKS}?note=visitor-text",
            json={"scenario": "success"},
            headers={"User-Agent": "visitor-agent", "X-Note": "visitor-text"},
        )
        event = await client.get(
            f"{API}/events/{response.json()['event_id']}",
            headers={"Authorization": f"Bearer {READONLY_KEY}"},
        )

    assert event.status_code == 200, event.text
    assert event.json()["source_ip"] is None
    assert event.json()["query_params"] == {}
    assert "visitor-agent" not in event.text
    assert "visitor-text" not in event.text
    assert lines("demo.accepted")
    for secret in ("visitor-agent", "203.0.113.77"):
        assert secret not in lines.text


async def test_unseeded_database(demo_app: FastAPI) -> None:
    async with visitor(demo_app) as client:
        response = await client.post(WEBHOOKS, json={"scenario": "success"})

    assert response.status_code == 503
    assert response.headers["content-type"] == "application/problem+json"
    assert await count_rows(demo_app, "events") == 0


async def test_disabled_endpoint(seeded: FastAPI) -> None:
    await execute(seeded, "UPDATE ingest_endpoints SET status = 'disabled'")

    async with visitor(seeded) as client:
        response = await client.post(WEBHOOKS, json={"scenario": "success"})

    assert response.status_code == 503


@pytest.mark.parametrize(
    ("path", "attempt", "expected"),
    [
        ("success", None, 200),
        ("recovers", "1", 503),
        ("recovers", "2", 503),
        ("recovers", "3", 200),
        ("recovers", "abc", 503),
        ("recovers", None, 503),
        ("dead_letter", "9", 503),
        ("other", None, 404),
    ],
)
async def test_receivers(demo_app: FastAPI, path: str, attempt: str | None, expected: int) -> None:
    headers = {} if attempt is None else {"X-Webhook-Observatory-Attempt": attempt}

    async with visitor(demo_app) as client:
        response = await client.post(f"/demo/receivers/{path}", headers=headers)

    assert response.status_code == expected


async def test_eleventh_webhook_in_a_minute(
    seeded: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A still clock, so the test cannot straddle two minutes.
    still = functools.partial(FixedWindowLimiter, clock=lambda: 600.0)
    monkeypatch.setattr("app.demo.limits.FixedWindowLimiter", still)
    before = await count_rows(seeded, "events")
    application = create_app(seeded.state.settings)
    async with application.router.lifespan_context(application):
        async with visitor(application) as client:
            # A forged forwarding header does not make a new client.
            responses = [
                await client.post(
                    WEBHOOKS,
                    json={"scenario": "success"},
                    headers={"X-Forwarded-For": f"198.51.100.{n}"},
                )
                for n in range(11)
            ]
        async with visitor(application, "198.51.100.200") as other:
            independent = await other.post(WEBHOOKS, json={"scenario": "success"})

    assert [r.status_code for r in responses] == [202] * 10 + [429]
    assert responses[-1].headers["retry-after"] == "60"
    assert independent.status_code == 202
    assert await count_rows(seeded, "events") == before + 11


async def test_hourly_cap_for_everybody_and_across_restarts(
    seeded: FastAPI, demo: Settings
) -> None:
    before = await count_rows(seeded, "events")
    for n in range(HOURLY_CAP):
        async with visitor(seeded, f"198.51.100.{n}") as client:
            response = await client.post(WEBHOOKS, json={"scenario": "success"})
            assert response.status_code == 202, response.text

    async with visitor(seeded, "203.0.113.1") as client:
        rejected = await client.post(WEBHOOKS, json={"scenario": "success"})
    restarted = create_app(demo)
    async with restarted.router.lifespan_context(restarted), visitor(restarted) as client:
        again = await client.post(WEBHOOKS, json={"scenario": "success"})

    assert rejected.status_code == again.status_code == 429
    assert rejected.headers["content-type"] == "application/problem+json"
    assert 1 <= int(rejected.headers["retry-after"]) <= 3600
    assert await count_rows(seeded, "events") == before + HOURLY_CAP


async def test_off_mode_has_no_routes_and_no_limits(
    client: AsyncClient, auth_headers: dict[str, str]
) -> None:
    for path in (WEBHOOKS, "/demo/receivers/success"):
        response = await client.post(path, json={"scenario": "success"})
        assert response.status_code == 404
        assert response.headers["content-type"] == "application/problem+json"
    responses = [await client.get(f"{API}/projects", headers=auth_headers) for _ in range(300)]
    assert {r.status_code for r in responses} == {200}
