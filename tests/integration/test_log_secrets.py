"""Security sweep over what is really written, at DEBUG: no secret and no payload, and no member
outside the fixed set. Scenarios of "Log lines never contain secrets or payloads"."""

import ast
import asyncio
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from fastapi import FastAPI
from httpx import AsyncClient

from app.config import Settings
from app.logging_config import CONTEXT_FIELDS, DETAIL_FIELDS, configure_logging
from tests.integration.delivery_helpers import (
    API,
    create_destination,
    create_endpoint,
    create_project,
    ingest,
    link,
)
from tests.integration.server_helpers import served_app
from tests.integration.test_ingest import url
from tests.integration.test_ingest_dedup import dedup_endpoint
from tests.integration.test_ingest_signatures import WRONG, sign
from tests.integration.worker_helpers import drain

pytestmark = pytest.mark.usefixtures("fake_dns")

APP_ROOT = Path(__file__).resolve().parents[2] / "app"
BASE_FIELDS = {"timestamp", "level", "service", "logger", "message"}
ALLOWED = BASE_FIELDS | set(CONTEXT_FIELDS) | set(DETAIL_FIELDS) | {"exception"}

SECRET = "whsec-s3cr3t-value"  # noqa: S105  (fake)
URL = "https://hooks.example.com/t/url-token-777"
AUTH = {"name": "X-Hook-Key", "value": "dest-secret-123"}


def assert_clean(written: str, secrets: list[str]) -> None:
    for secret in secrets:
        assert secret not in written


def assert_fixed_members(records: list[dict[str, Any]]) -> None:
    own = [r for r in records if r["logger"].startswith("app.")]
    # An empty list would make the check pass without checking anything.
    assert own
    for record in own:
        assert set(record) <= ALLOWED, record


async def test_admin_traffic(
    app: FastAPI,
    settings: Settings,
    auth_headers: dict[str, str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    key = settings.admin_api_key.get_secret_value()
    debug = settings.model_copy(update={"log_level": "DEBUG"})
    wrong = "wrong-key-0123456789"

    async with served_app(debug, capsys) as served:
        async with AsyncClient(base_url=served.url, headers=auth_headers) as admin:
            assert (await admin.get(f"{API}/projects")).status_code == 200
            rejected = await admin.get(
                f"{API}/projects", headers={"Authorization": f"Bearer {wrong}"}
            )
            assert rejected.status_code == 401
            project_id = await create_project(admin)
            await create_destination(admin, project_id, url=URL, auth_header=AUTH)
            # A rejected URL, so that the flow has a record of our own to inspect.
            refused = await admin.post(
                f"{API}/projects/{project_id}/destinations",
                json={"name": "Internal", "url": "https://internal.example.com/t/url-token-777"},
            )
            assert refused.status_code == 422
            created = await admin.post(
                f"{API}/projects/{project_id}/endpoints",
                json={"name": "Stripe", "signature_secret": SECRET},
            )
            assert created.status_code == 201
        records = served.records()
        written = served.out + served.err

    assert [r for r in records if r["logger"] == "uvicorn.access"]
    assert_clean(
        written,
        [key, wrong, "url-token-777", "dest-secret-123", SECRET, created.json()["token"]],
    )
    assert_fixed_members(records)


async def test_ingest_traffic(
    admin_client: AsyncClient, settings: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    endpoint = await dedup_endpoint(admin_client, signature_secret=SECRET)
    debug = settings.model_copy(update={"log_level": "DEBUG"})
    body = b"body-marker-555"
    signature = sign(SECRET, body)
    headers = {
        "Authorization": "Bearer abc123",
        "Cookie": "session=c00kie",
        "X-Event-Id": "evt_secret_1",
        "X-Signature": signature,
    }
    target = f"{url(endpoint)}?api_key=q-secret"

    async with served_app(debug, capsys) as served:
        async with AsyncClient(base_url=served.url) as sender:
            first = await sender.post(target, content=body, headers=headers)
            second = await sender.post(target, content=body, headers=headers)
            third = await sender.post(
                target, content=body, headers=headers | {"X-Signature": WRONG}
            )
        records = served.records()
        written = served.out + served.err

    assert [r.status_code for r in (first, second, third)] == [202, 200, 401]
    messages = [r["message"] for r in records if r["logger"].startswith("app.")]
    assert messages == ["ingest.accepted", "ingest.duplicate", "ingest.signature_rejected"]
    assert len([r for r in records if r["logger"] == "uvicorn.access"]) == 3
    assert_clean(
        written,
        [
            endpoint["token"],
            "q-secret",
            "abc123",
            "c00kie",
            "evt_secret_1",
            "body-marker-555",
            SECRET,
            signature,
            WRONG,
        ],
    )
    assert_fixed_members(records)


async def test_event_filter_by_provider_id(
    admin_client: AsyncClient,
    settings: Settings,
    auth_headers: dict[str, str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The admin API filters events by the provider's id, which travels in the query string."""
    endpoint = await dedup_endpoint(admin_client)
    stored = await admin_client.post(url(endpoint), headers={"X-Event-Id": "evt_secret_1"})
    assert stored.status_code == 202
    debug = settings.model_copy(update={"log_level": "DEBUG"})
    queries = [
        "external_event_id=evt_secret_1",
        "external%5Fevent%5Fid=evt_secret_1",
        "external_event_id=evt_secret_2&limit=2&external_event_id=evt_secret_1",
    ]

    async with served_app(debug, capsys) as served:
        async with AsyncClient(base_url=served.url, headers=auth_headers) as admin:
            responses = [await admin.get(f"{API}/events?{query}") for query in queries]
        records = served.records()
        written = served.out + served.err

    # The filter still works: only what is written changes. The last repeated value wins.
    for response in responses:
        assert [item["id"] for item in response.json()["items"]] == [stored.json()["event_id"]]
    access = [r["message"] for r in records if r["logger"] == "uvicorn.access"]
    assert [message.split('"')[1] for message in access] == [
        f"GET {API}/events?external_event_id=[REDACTED] HTTP/1.1",
        f"GET {API}/events?external%5Fevent%5Fid=[REDACTED] HTTP/1.1",
        f"GET {API}/events?external_event_id=[REDACTED]&limit=2&external_event_id=[REDACTED]"
        " HTTP/1.1",
    ]
    assert_clean(written, ["evt_secret_1", "evt_secret_2"])


async def test_delivery_traffic(
    app: FastAPI,
    client: AsyncClient,
    admin_client: AsyncClient,
    settings: Settings,
    log_lines: Callable[..., Any],
) -> None:
    worker_settings = settings.model_copy(update={"worker_poll_interval_seconds": 0.05})
    project_id = await create_project(admin_client)
    endpoint = await create_endpoint(admin_client, project_id)
    for name, timeout_ms in (("ok", 5000), ("fails", 5000), ("slow", 1000)):
        destination = await create_destination(
            admin_client,
            project_id,
            name=name,
            url=f"{URL}/{name}",
            timeout_ms=timeout_ms,
            auth_header=AUTH,
        )
        await link(admin_client, endpoint, destination)
    await ingest(client, endpoint, b"body-marker-555")
    configure_logging(worker_settings.model_copy(update={"log_level": "DEBUG"}), "worker")
    lines = log_lines(logging.DEBUG, "worker")

    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(5)
        return httpx.Response(200)

    with respx.mock:
        respx.post(f"{URL}/ok").respond(200, content=b"resp-marker-999")
        respx.post(f"{URL}/fails").respond(500, content=b"resp-marker-999")
        respx.post(f"{URL}/slow").mock(side_effect=slow)
        await drain(app, worker_settings)

    assert len(lines("delivery.succeeded")) == 1
    assert sorted(r["error_code"] for r in lines("delivery.retry_scheduled")) == [
        "http_500",
        "timeout",
    ]
    assert_clean(
        lines.text, ["url-token-777", "dest-secret-123", "body-marker-555", "resp-marker-999"]
    )
    assert_fixed_members(lines())


def test_every_extra_key_in_the_code_is_in_the_fixed_set() -> None:
    """The formatter drops unknown names silently: catch a forgotten one here."""
    keys: set[str] = set()
    for path in APP_ROOT.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            for keyword in node.keywords:
                if keyword.arg != "extra" or not isinstance(node.func, ast.Attribute):
                    continue
                if not (isinstance(node.func.value, ast.Name) and node.func.value.id == "logger"):
                    continue
                # A literal dict, or the keys cannot be checked.
                assert isinstance(keyword.value, ast.Dict), f"{path}:{node.lineno}"
                keys |= {ast.literal_eval(key) for key in keyword.value.keys}

    assert keys
    assert keys <= set(CONTEXT_FIELDS) | set(DETAIL_FIELDS)
