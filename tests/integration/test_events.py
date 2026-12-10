from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response

from app.events.models import Event
from tests.integration.delivery_helpers import deliveries_of, setup_route

API = "/api/v1"
EVENTS = f"{API}/events"
UNKNOWN_ID = "6f1c3a7e-0000-4000-8000-000000000000"
SUMMARY_KEYS = {
    "id",
    "endpoint_id",
    "project_id",
    "external_event_id",
    "method",
    "content_type",
    "body_size",
    "source_ip",
    "received_at",
    "delivery_summary",
}


async def create_project(admin: AsyncClient) -> str:
    return (await admin.post(f"{API}/projects", json={"name": "Payments"})).json()["id"]


async def create_endpoint(admin: AsyncClient, project_id: str | None = None) -> dict[str, Any]:
    project_id = project_id or await create_project(admin)
    response = await admin.post(f"{API}/projects/{project_id}/endpoints", json={"name": "Stripe"})
    assert response.status_code == 201, response.text
    return response.json()


async def send(
    admin: AsyncClient,
    endpoint: dict[str, Any],
    body: bytes = b"x",
    content_type: str | None = None,
) -> str:
    """Ingest through the public route and return the event id."""
    headers = {"Content-Type": content_type} if content_type else {}
    response = await admin.post(f"/ingest/{endpoint['token']}", content=body, headers=headers)
    assert response.status_code == 202, response.text
    return response.json()["event_id"]


async def listed(admin: AsyncClient, **params: Any) -> list[str]:
    response = await admin.get(EVENTS, params=params)
    assert response.status_code == 200, response.text
    return [item["id"] for item in response.json()["items"]]


def assert_problem(response: Response, status: int, field: str | None = None) -> None:
    assert response.status_code == status, response.text
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["status"] == status
    if field:
        assert field in [error["loc"][-1] for error in response.json()["errors"]]


# Representation


async def test_list_item_shape(admin_client: AsyncClient) -> None:
    endpoint = await create_endpoint(admin_client)
    await send(admin_client, endpoint)

    [item] = (await admin_client.get(EVENTS)).json()["items"]

    assert set(item) == SUMMARY_KEYS
    assert item["project_id"] == endpoint["project_id"]
    assert item["source_ip"] == "127.0.0.1"
    assert datetime.fromisoformat(item["received_at"]).utcoffset() == timedelta(0)


# List


async def test_newest_first(admin_client: AsyncClient) -> None:
    endpoint = await create_endpoint(admin_client)
    ids = [await send(admin_client, endpoint) for _ in range(3)]

    body = (await admin_client.get(EVENTS)).json()

    assert [item["id"] for item in body["items"]] == ids[::-1]
    assert body["next_cursor"] is None


async def test_filter_by_endpoint_and_project(admin_client: AsyncClient) -> None:
    project_id = await create_project(admin_client)
    first = await create_endpoint(admin_client, project_id)
    second = await create_endpoint(admin_client, project_id)
    other = await create_endpoint(admin_client)
    a = await send(admin_client, first)
    b = await send(admin_client, first)
    c = await send(admin_client, second)
    await send(admin_client, other)

    assert await listed(admin_client, endpoint_id=first["id"]) == [b, a]
    assert await listed(admin_client, project_id=project_id) == [c, b, a]
    items = (await admin_client.get(EVENTS, params={"project_id": project_id})).json()["items"]
    assert {item["project_id"] for item in items} == {project_id}


async def insert_at(app: FastAPI, endpoint: dict[str, Any], received_at: datetime) -> str:
    async with app.state.sessionmaker() as session:
        event = Event(
            endpoint_id=UUID(endpoint["id"]),
            method="POST",
            raw_body=b"",
            body_size=0,
            headers={},
            query_params={},
            received_at=received_at,
        )
        session.add(event)
        await session.commit()
        return str(event.id)


async def test_time_window(admin_client: AsyncClient, app: FastAPI) -> None:
    endpoint = await create_endpoint(admin_client)
    day = datetime(2026, 1, 15, tzinfo=UTC)
    ids = [await insert_at(app, endpoint, day.replace(hour=hour)) for hour in (10, 11, 12)]

    found = await listed(
        admin_client, **{"from": "2026-01-15T11:00:00Z", "to": "2026-01-15T12:00:00Z"}
    )

    # `from` is inclusive, `to` exclusive.
    assert found == [ids[1]]


async def test_filters_combine_with_pagination(admin_client: AsyncClient) -> None:
    wanted = await create_endpoint(admin_client)
    other = await create_endpoint(admin_client)
    ids: list[str] = []
    for index in range(8):
        if index % 3 == 1:
            await send(admin_client, other)
        else:
            ids.append(await send(admin_client, wanted))
    assert len(ids) == 5

    pages: list[list[str]] = []
    params: dict[str, Any] = {"endpoint_id": wanted["id"], "limit": 2}
    while True:
        body = (await admin_client.get(EVENTS, params=params)).json()
        pages.append([item["id"] for item in body["items"]])
        if body["next_cursor"] is None:
            break
        params["cursor"] = body["next_cursor"]

    assert [len(page) for page in pages] == [2, 2, 1]
    assert [event_id for page in pages for event_id in page] == ids[::-1]


@pytest.mark.parametrize("name", ["endpoint_id", "project_id"])
async def test_unknown_filter_target_is_empty(admin_client: AsyncClient, name: str) -> None:
    await send(admin_client, await create_endpoint(admin_client))

    response = await admin_client.get(EVENTS, params={name: UNKNOWN_ID})

    assert response.status_code == 200
    assert response.json() == {"items": [], "next_cursor": None}


async def endpoint_with_ids(admin: AsyncClient) -> dict[str, Any]:
    endpoint = await create_endpoint(admin)
    response = await admin.patch(
        f"{API}/endpoints/{endpoint['id']}", json={"event_id_header": "X-Event-Id"}
    )
    assert response.status_code == 200, response.text
    return endpoint


async def send_id(admin: AsyncClient, endpoint: dict[str, Any], event_id: str) -> str:
    response = await admin.post(f"/ingest/{endpoint['token']}", headers={"X-Event-Id": event_id})
    assert response.status_code == 202, response.text
    return response.json()["event_id"]


async def test_external_event_id_in_list_and_detail(admin_client: AsyncClient) -> None:
    without = await send(admin_client, await create_endpoint(admin_client))
    with_id = await send_id(admin_client, await endpoint_with_ids(admin_client), "evt_123")

    items = (await admin_client.get(EVENTS)).json()["items"]

    assert {item["id"]: item["external_event_id"] for item in items} == {
        without: None,
        with_id: "evt_123",
    }
    detail = (await admin_client.get(f"{EVENTS}/{with_id}")).json()
    assert detail["external_event_id"] == "evt_123"


async def test_filter_by_external_event_id(admin_client: AsyncClient) -> None:
    first = await endpoint_with_ids(admin_client)
    second = await endpoint_with_ids(admin_client)
    one = await send_id(admin_client, first, "evt_1")
    await send_id(admin_client, first, "evt_2")
    other = await send_id(admin_client, second, "evt_1")

    assert await listed(admin_client, external_event_id="evt_1") == [other, one]
    assert await listed(admin_client, external_event_id="evt_1", endpoint_id=first["id"]) == [one]


@pytest.mark.parametrize("value", ["evt_12", "EVT_123", "evt_unknown"])
async def test_external_event_id_filter_is_exact(admin_client: AsyncClient, value: str) -> None:
    await send_id(admin_client, await endpoint_with_ids(admin_client), "evt_123")

    response = await admin_client.get(EVENTS, params={"external_event_id": value})

    assert response.status_code == 200
    assert response.json() == {"items": [], "next_cursor": None}


async def test_events_of_revoked_endpoints_remain_listed(admin_client: AsyncClient) -> None:
    endpoint = await create_endpoint(admin_client)
    event_id = await send(admin_client, endpoint)
    await admin_client.post(f"{API}/endpoints/{endpoint['id']}/revoke")

    assert await listed(admin_client, endpoint_id=endpoint["id"]) == [event_id]


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("endpoint_id", "not-a-uuid"),
        ("project_id", "not-a-uuid"),
        ("from", "yesterday"),
        ("from", "1768478400"),
        ("to", "2026-01-15T12:00:00"),
        ("limit", "201"),
        ("external_event_id", ""),
        ("external_event_id", "x" * 256),
    ],
)
async def test_invalid_list_parameters(admin_client: AsyncClient, name: str, value: str) -> None:
    assert_problem(await admin_client.get(EVENTS, params={name: value}), 422, name)


# Detail


@pytest.mark.parametrize(
    ("raw", "body", "body_base64"),
    [
        ('{"amount": 10, "note": "café"}'.encode(), '{"amount": 10, "note": "café"}', None),
        (bytes([0x00, 0xFF, 0xFE, 0x80, 0x0A]), None, "AP/+gAo="),
        (b"", "", None),
    ],
)
async def test_detail_body(
    admin_client: AsyncClient, raw: bytes, body: str | None, body_base64: str | None
) -> None:
    event_id = await send(admin_client, await create_endpoint(admin_client), raw)

    response = await admin_client.get(f"{EVENTS}/{event_id}")

    assert response.status_code == 200
    detail = response.json()
    assert set(detail) == SUMMARY_KEYS | {
        "headers",
        "query_params",
        "body",
        "body_base64",
        "deliveries",
    }
    assert detail["body"] == body
    assert detail["body_base64"] == body_base64


async def test_detail_without_deliveries(admin_client: AsyncClient) -> None:
    event_id = await send(admin_client, await create_endpoint(admin_client))

    response = await admin_client.get(f"{EVENTS}/{event_id}")

    assert response.json()["deliveries"] == []


@pytest.mark.usefixtures("fake_dns")
async def test_detail_lists_the_deliveries_of_the_event(
    admin_client: AsyncClient, app: FastAPI
) -> None:
    endpoint, destinations = await setup_route(admin_client, destinations=2)
    event_id = await send(admin_client, endpoint)
    await send(admin_client, endpoint)  # another event: its deliveries are not listed

    response = await admin_client.get(f"{EVENTS}/{event_id}")

    deliveries = response.json()["deliveries"]
    assert len(deliveries) == 2
    assert {delivery["destination_id"] for delivery in deliveries} == {
        d["id"] for d in destinations
    }
    assert {delivery["event_id"] for delivery in deliveries} == {event_id}
    assert [d["id"] for d in deliveries] == [
        str(row["id"]) for row in await deliveries_of(app, event_id)
    ]
    assert all(delivery["status"] == "pending" for delivery in deliveries)


@pytest.mark.parametrize("suffix", ["", "/body"])
async def test_unknown_and_malformed_ids(admin_client: AsyncClient, suffix: str) -> None:
    assert_problem(await admin_client.get(f"{EVENTS}/{UNKNOWN_ID}{suffix}"), 404)
    assert_problem(await admin_client.get(f"{EVENTS}/not-a-uuid{suffix}"), 422, "event_id")


# Body download


async def test_download_preserves_bytes_and_content_type(admin_client: AsyncClient) -> None:
    raw = "héllo".encode()
    event_id = await send(admin_client, await create_endpoint(admin_client), raw, "text/plain")

    response = await admin_client.get(f"{EVENTS}/{event_id}/body")

    assert response.status_code == 200
    assert response.content == raw
    assert response.headers["content-type"] == "text/plain"


async def test_download_without_content_type(admin_client: AsyncClient) -> None:
    event_id = await send(admin_client, await create_endpoint(admin_client))

    response = await admin_client.get(f"{EVENTS}/{event_id}/body")

    assert response.headers["content-type"] == "application/octet-stream"


async def test_untrusted_html_is_not_rendered(admin_client: AsyncClient) -> None:
    event_id = await send(
        admin_client,
        await create_endpoint(admin_client),
        b"<script>alert(1)</script>",
        "text/html",
    )

    response = await admin_client.get(f"{EVENTS}/{event_id}/body")

    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["content-disposition"].startswith("attachment")
    assert response.headers["content-security-policy"] == "sandbox"


# Auth


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong-key"}])
async def test_unauthenticated_reads_reveal_nothing(
    client: AsyncClient, auth_headers: dict[str, str], headers: dict[str, str]
) -> None:
    project = await client.post(f"{API}/projects", json={"name": "P"}, headers=auth_headers)
    endpoint = await client.post(
        f"{API}/projects/{project.json()['id']}/endpoints",
        json={"name": "S"},
        headers=auth_headers,
    )
    sent = await client.post(f"/ingest/{endpoint.json()['token']}", content=b"private-payload")
    event_id = sent.json()["event_id"]

    for path in (EVENTS, f"{EVENTS}/{event_id}", f"{EVENTS}/{event_id}/body"):
        response = await client.get(path, headers=headers)
        assert_problem(response, 401)
        assert "private-payload" not in response.text
        assert event_id not in response.json()["detail"]
