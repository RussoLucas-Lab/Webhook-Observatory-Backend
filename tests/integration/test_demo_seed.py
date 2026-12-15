"""The demo data. Scenarios of the `demo-mode` capability."""

import logging
import os
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient

from app.config import Settings
from app.demo.seed import history_hours
from app.worker.claim import claim_batch
from tests.conftest import LogLines
from tests.integration.delivery_helpers import API, count_rows, execute, fetch
from tests.integration.demo_helpers import READONLY_KEY, demo_settings, run_seed

ROOT = Path(__file__).resolve().parents[2]
TABLES = [
    "projects",
    "ingest_endpoints",
    "destinations",
    "endpoint_destinations",
    "events",
    "deliveries",
    "delivery_attempts",
]


async def counts(app: FastAPI) -> dict[str, int]:
    return {table: await count_rows(app, table) for table in TABLES}


async def events(app: FastAPI) -> dict[Any, tuple[Any, ...]]:
    rows = await fetch(app, "SELECT id, received_at, raw_body FROM events")
    return {row["id"]: (row["received_at"], row["raw_body"]) for row in rows}


async def hours_with_events(app: FastAPI) -> set[datetime]:
    sql = "SELECT DISTINCT date_trunc('hour', received_at, 'UTC') AS h FROM events"
    return {row["h"] for row in await fetch(app, sql)}


async def test_first_run(app: FastAPI, settings: Settings) -> None:
    await run_seed(app, demo_settings(settings))

    links = await fetch(
        app,
        "SELECT p.name AS project, e.status AS endpoint, d.status AS destination, d.url "
        "FROM endpoint_destinations ed "
        "JOIN ingest_endpoints e ON e.id = ed.endpoint_id "
        "JOIN destinations d ON d.id = ed.destination_id "
        "JOIN projects p ON p.id = e.project_id",
    )
    assert len(links) == 3
    assert {(r["project"], r["endpoint"], r["destination"]) for r in links} == {
        ("Demo Store", "active", "active")
    }
    assert {r["url"] for r in links} == {
        f"https://demo.example.com/demo/receivers/{name}"
        for name in ("success", "recovers", "dead_letter")
    }
    totals = await counts(app)
    assert (totals["projects"], totals["ingest_endpoints"], totals["destinations"]) == (1, 3, 3)


async def test_history_has_every_outcome_and_one_replay(app: FastAPI, settings: Settings) -> None:
    now = datetime.now(UTC)
    await run_seed(app, demo_settings(settings), now)

    assert await hours_with_events(app) >= set(history_hours(demo_settings(settings), now))
    outcomes = await fetch(
        app,
        "SELECT DISTINCT status::text AS status, attempt_count, is_replay FROM deliveries",
    )
    assert {(r["status"], r["attempt_count"], r["is_replay"]) for r in outcomes} == {
        ("succeeded", 1, False),
        ("succeeded", 3, False),
        ("dead_letter", 3, False),
        ("succeeded", 1, True),
    }
    [replayed] = await fetch(
        app,
        "SELECT array_agg(status::text ORDER BY created_at) AS statuses FROM deliveries "
        "WHERE event_id IN (SELECT event_id FROM deliveries WHERE is_replay)",
    )
    assert replayed["statuses"] == ["dead_letter", "succeeded"]
    [future] = await fetch(
        app, "SELECT count(*) AS n FROM delivery_attempts WHERE finished_at > :now", now=now
    )
    assert future["n"] == 0


async def test_second_run_changes_nothing(app: FastAPI, settings: Settings) -> None:
    now = datetime.now(UTC)
    await run_seed(app, demo_settings(settings), now)
    before = await counts(app), await events(app)

    await run_seed(app, demo_settings(settings), now)

    assert (await counts(app), await events(app)) == before


async def test_a_gap_is_filled(app: FastAPI, settings: Settings) -> None:
    now = datetime.now(UTC)
    await run_seed(app, demo_settings(settings), now - timedelta(hours=48))
    before = await events(app)

    await run_seed(app, demo_settings(settings), now)

    after = await events(app)
    assert {key: after[key] for key in before} == before
    current = now.replace(minute=0, second=0, microsecond=0)
    last_48 = {current - timedelta(hours=back) for back in range(1, 49)}
    assert await hours_with_events(app) >= last_48


async def test_window_is_limited_by_retention(app: FastAPI, settings: Settings) -> None:
    now = datetime.now(UTC)

    await run_seed(app, demo_settings(settings, retention_days=2), now)

    [row] = await fetch(app, "SELECT min(received_at) AS oldest FROM events")
    assert row["oldest"] >= now - timedelta(days=2)


async def test_new_public_url(app: FastAPI, settings: Settings) -> None:
    await run_seed(app, demo_settings(settings, public_base_url="https://old.example.com"))

    await run_seed(app, demo_settings(settings, public_base_url="https://new.example.com"))

    rows = await fetch(app, "SELECT url FROM destinations")
    assert len(rows) == 3
    assert all(r["url"].startswith("https://new.example.com/demo/receivers/") for r in rows)


async def test_a_failed_seed_writes_nothing(
    app: FastAPI, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken() -> str:
        raise RuntimeError("boom")

    # Fails after the project has been inserted.
    monkeypatch.setattr("app.demo.seed.generate_token", broken)

    with pytest.raises(RuntimeError):
        await run_seed(app, demo_settings(settings))

    assert set((await counts(app)).values()) == {0}


async def test_dashboard_has_data(
    app: FastAPI, settings: Settings, client: AsyncClient, auth_headers: dict[str, str]
) -> None:
    await run_seed(app, demo_settings(settings))
    today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)

    response = await client.get(
        f"{API}/stats/timeseries",
        params={
            "from": (today - timedelta(days=5)).isoformat(),
            "to": today.isoformat(),
            "bucket": "day",
        },
        headers=auth_headers,
    )

    assert response.status_code == 200, response.text
    buckets = response.json()["buckets"]
    assert len(buckets) == 5
    assert all(bucket["events_received"] > 0 for bucket in buckets)


async def test_worker_claims_nothing(app: FastAPI, settings: Settings) -> None:
    await run_seed(app, demo_settings(settings))
    # Even once everything looks overdue.
    await execute(app, "UPDATE deliveries SET next_attempt_at = now() - interval '1 hour'")

    async with app.state.sessionmaker() as session:
        batch = await claim_batch(session, 100, 60)

    assert batch.jobs == []
    assert batch.recovered == []


async def test_no_token_in_logs(
    app: FastAPI, settings: Settings, log_lines: Callable[..., LogLines]
) -> None:
    lines = log_lines(logging.DEBUG, "seed")

    await run_seed(app, demo_settings(settings))

    for row in await fetch(app, "SELECT token_hash, token_prefix FROM ingest_endpoints"):
        assert row["token_hash"] not in lines.text
        assert row["token_prefix"] not in lines.text


def run_command(settings: Settings, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "app.demo.seed"],
        cwd=ROOT,
        env=os.environ
        | {
            "DATABASE_URL": settings.database_url.get_secret_value(),
            "READONLY_API_KEY": READONLY_KEY,
            "LOG_LEVEL": "DEBUG",
        }
        | env,
        capture_output=True,
        text=True,
        timeout=60,
    )


async def test_command_seeds_without_printing_tokens(app: FastAPI, settings: Settings) -> None:
    result = run_command(settings, DEMO_MODE="true")

    assert result.returncode == 0, result.stderr
    assert await count_rows(app, "ingest_endpoints") == 3
    output = result.stdout + result.stderr
    for row in await fetch(app, "SELECT token_hash, token_prefix FROM ingest_endpoints"):
        assert row["token_hash"] not in output
        assert row["token_prefix"] not in output


async def test_command_refuses_outside_demo_mode(app: FastAPI, settings: Settings) -> None:
    result = run_command(settings, DEMO_MODE="false")

    assert result.returncode != 0
    assert set((await counts(app)).values()) == {0}
