import asyncio
import logging
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import pytest
import uvicorn
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import func, text

from app.config import Settings
from app.endpoints.models import EndpointStatus, IngestEndpoint

API = "/api/v1"
LIMIT = 1024
BINARY = bytes([0x00, 0xFF, 0xFE, 0x80, 0x0A])


async def create_endpoint(admin: AsyncClient) -> dict[str, Any]:
    project = await admin.post(f"{API}/projects", json={"name": "Payments"})
    response = await admin.post(
        f"{API}/projects/{project.json()['id']}/endpoints", json={"name": "Stripe"}
    )
    assert response.status_code == 201, response.text
    return response.json()


def url(endpoint: dict[str, Any]) -> str:
    return f"/ingest/{endpoint['token']}"


async def set_status(admin: AsyncClient, endpoint: dict[str, Any], status: str) -> None:
    item = f"{API}/endpoints/{endpoint['id']}"
    if status == "revoked":
        response = await admin.post(f"{item}/revoke")
    else:
        response = await admin.patch(item, json={"status": status})
    assert response.status_code == 200, response.text


async def accepted(response: Response, admin: AsyncClient) -> dict[str, Any]:
    """The stored event behind a `202`."""
    assert response.status_code == 202, response.text
    detail = await admin.get(f"{API}/events/{response.json()['event_id']}")
    assert detail.status_code == 200, detail.text
    return detail.json()


async def stored_body(admin: AsyncClient, event: dict[str, Any]) -> bytes:
    return (await admin.get(f"{API}/events/{event['id']}/body")).content


async def count_events(app: FastAPI) -> int:
    async with app.state.engine.connect() as connection:
        return await connection.scalar(text("SELECT count(*) FROM events"))


def assert_problem(response: Response, status: int) -> None:
    assert response.status_code == status, response.text
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["status"] == status


@pytest.fixture
def small_limit(app: FastAPI) -> None:
    app.state.settings = app.state.settings.model_copy(update={"max_ingest_body_bytes": LIMIT})


# Accept


async def test_json_webhook_is_accepted(client: AsyncClient, admin_client: AsyncClient) -> None:
    endpoint = await create_endpoint(admin_client)

    # `client` sends no Authorization header.
    response = await client.post(
        url(endpoint),
        content=b'{"type":"payment.succeeded"}',
        headers={"Content-Type": "application/json"},
    )

    assert set(response.json()) == {"event_id", "status", "received_at"}
    assert response.json()["status"] == "accepted"
    event = await accepted(response, admin_client)
    assert event["endpoint_id"] == endpoint["id"]
    assert event["method"] == "POST"
    assert event["content_type"] == "application/json"
    assert event["body_size"] == 28
    assert event["received_at"] == response.json()["received_at"]


async def test_every_request_is_a_new_event(
    client: AsyncClient, admin_client: AsyncClient, app: FastAPI
) -> None:
    endpoint = await create_endpoint(admin_client)
    # Deduplication is opt-in: without the setting nothing is compared.
    assert endpoint["event_id_header"] is None

    first = await client.post(url(endpoint), content=b"same")
    second = await client.post(url(endpoint), content=b"same")

    assert first.status_code == second.status_code == 202
    assert first.json()["event_id"] != second.json()["event_id"]
    assert await count_events(app) == 2


async def test_repeated_event_id_is_not_a_new_event(
    client: AsyncClient, admin_client: AsyncClient, app: FastAPI
) -> None:
    endpoint = await create_endpoint(admin_client)
    await admin_client.patch(
        f"{API}/endpoints/{endpoint['id']}", json={"event_id_header": "X-Event-Id"}
    )
    headers = {"X-Event-Id": "evt_123"}

    first = await client.post(url(endpoint), content=b"same", headers=headers)
    second = await client.post(url(endpoint), content=b"same", headers=headers)

    assert (first.status_code, first.json()["status"]) == (202, "accepted")
    assert (second.status_code, second.json()["status"]) == (200, "duplicate")
    assert first.json()["event_id"] == second.json()["event_id"]
    assert await count_events(app) == 1


async def test_no_signature_needed_without_a_secret(
    client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint = await create_endpoint(admin_client)

    assert endpoint["has_signature_secret"] is False
    assert (await client.post(url(endpoint), content=b"x")).status_code == 202


# Byte-exact


@pytest.mark.parametrize(
    ("content_type", "body"),
    [
        ("application/x-www-form-urlencoded", b"a=1&b=%20x"),
        ("application/json", b'{ "b":1,  "a" :2 }'),
        ("application/octet-stream", BINARY),
    ],
)
async def test_body_is_stored_byte_exact(
    client: AsyncClient, admin_client: AsyncClient, content_type: str, body: bytes
) -> None:
    endpoint = await create_endpoint(admin_client)

    response = await client.post(
        url(endpoint), content=body, headers={"Content-Type": content_type}
    )

    event = await accepted(response, admin_client)
    assert event["content_type"] == content_type
    assert event["body_size"] == len(body)
    assert await stored_body(admin_client, event) == body


async def test_empty_body_without_content_type(
    client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint = await create_endpoint(admin_client)

    event = await accepted(await client.post(url(endpoint)), admin_client)

    assert event["body_size"] == 0
    assert event["content_type"] is None
    assert event["body"] == ""


# 404


async def test_unknown_token(client: AsyncClient, app: FastAPI) -> None:
    assert_problem(await client.post("/ingest/not-a-real-token", content=b"x"), 404)
    assert await count_events(app) == 0


async def test_disabled_endpoint_until_re_enabled(
    client: AsyncClient, admin_client: AsyncClient, app: FastAPI
) -> None:
    endpoint = await create_endpoint(admin_client)
    await set_status(admin_client, endpoint, "disabled")

    assert_problem(await client.post(url(endpoint), content=b"x"), 404)
    assert await count_events(app) == 0

    await set_status(admin_client, endpoint, "active")
    assert (await client.post(url(endpoint), content=b"x")).status_code == 202


async def test_unknown_disabled_and_revoked_are_identical(
    client: AsyncClient, admin_client: AsyncClient, app: FastAPI
) -> None:
    disabled = await create_endpoint(admin_client)
    revoked = await create_endpoint(admin_client)
    await set_status(admin_client, disabled, "disabled")
    await set_status(admin_client, revoked, "revoked")

    paths = [url(disabled), url(revoked), "/ingest/not-a-real-token"]
    responses = [await client.post(path, content=b"x") for path in paths]

    for response in responses:
        assert_problem(response, 404)
    assert len({response.content for response in responses}) == 1
    assert len({response.headers["content-type"] for response in responses}) == 1
    assert await count_events(app) == 0


async def test_admin_key_is_not_a_token(
    client: AsyncClient, settings: Settings, app: FastAPI
) -> None:
    key = settings.admin_api_key.get_secret_value()

    assert_problem(await client.post(f"/ingest/{key}", content=b"x"), 404)
    assert await count_events(app) == 0


# 405


@pytest.mark.parametrize("method", ["GET", "PUT"])
async def test_only_post_is_accepted(
    client: AsyncClient, admin_client: AsyncClient, app: FastAPI, method: str
) -> None:
    endpoint = await create_endpoint(admin_client)

    response = await client.request(method, url(endpoint))

    assert_problem(response, 405)
    assert endpoint["token"] not in response.text
    assert await count_events(app) == 0


@pytest.mark.parametrize(
    "template", ["/ingest/{}/", "/ingest/{}/extra", "//ingest/{}", "//ingest/{}/"]
)
async def test_malformed_ingest_url_never_returns_the_token(
    client: AsyncClient, admin_client: AsyncClient, app: FastAPI, template: str
) -> None:
    token = (await create_endpoint(admin_client))["token"]

    # Absolute: httpx would read a leading `//` as a host name.
    response = await client.post("http://test" + template.format(token), content=b"x")

    assert response.request.url.path == template.format(token)
    assert_problem(response, 404)
    assert token not in response.text
    assert token not in str(response.headers)
    assert await count_events(app) == 0


# 413


async def chunks(*parts: bytes) -> AsyncIterator[bytes]:
    """A body without `Content-Length`: httpx sends it chunked."""
    for part in parts:
        yield part


@pytest.mark.usefixtures("small_limit")
async def test_declared_length_over_the_limit_is_rejected_before_reading(
    client: AsyncClient, admin_client: AsyncClient, app: FastAPI
) -> None:
    endpoint = await create_endpoint(admin_client)
    read: list[bool] = []

    async def body() -> AsyncIterator[bytes]:
        read.append(True)
        yield b"x" * (LIMIT + 1)

    response = await client.post(
        url(endpoint), content=body(), headers={"Content-Length": str(LIMIT + 1)}
    )

    assert_problem(response, 413)
    assert not read
    assert await count_events(app) == 0


@pytest.mark.usefixtures("small_limit")
async def test_chunked_body_over_the_limit(
    client: AsyncClient, admin_client: AsyncClient, app: FastAPI
) -> None:
    endpoint = await create_endpoint(admin_client)

    response = await client.post(url(endpoint), content=chunks(*[b"x" * 512] * 4))

    assert "content-length" not in response.request.headers
    assert_problem(response, 413)
    assert await count_events(app) == 0


@pytest.mark.usefixtures("small_limit")
async def test_body_of_exactly_the_limit(client: AsyncClient, admin_client: AsyncClient) -> None:
    endpoint = await create_endpoint(admin_client)

    response = await client.post(url(endpoint), content=b"x" * LIMIT)

    assert (await accepted(response, admin_client))["body_size"] == LIMIT


@pytest.mark.usefixtures("small_limit")
async def test_oversized_request_to_unknown_token_is_404(client: AsyncClient) -> None:
    assert_problem(await client.post("/ingest/not-a-real-token", content=b"x" * 2048), 404)


# Headers


async def test_sensitive_headers_are_redacted(
    client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint = await create_endpoint(admin_client)
    secrets = {
        "Authorization": "Bearer abc123",
        "Cookie": "sid=xyz",
        "X-Api-Key": "k-1",
        "X-Webhook-Token": "t-2",
        "X-Client-Secret": "s-3",
        "X-Session-Id": "s-4",
    }

    response = await client.post(url(endpoint), headers=secrets)

    event = await accepted(response, admin_client)
    for name in secrets:
        assert event["headers"][name.lower()] == "[REDACTED]"
    detail = (await admin_client.get(f"{API}/events/{event['id']}")).text
    for value in ("abc123", "sid=xyz", "k-1", "t-2", "s-3", "s-4"):
        # Quoted or space-led, so a random UUID cannot match by accident.
        assert f'"{value}"' not in detail
        assert f" {value}" not in detail


async def test_ordinary_and_repeated_headers(
    client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint = await create_endpoint(admin_client)
    headers = [
        ("User-Agent", "Stripe/1.0"),
        ("X-Request-Id", "req_42"),
        ("X-Tag", "a"),
        ("X-Tag", "b"),
    ]

    event = await accepted(await client.post(url(endpoint), headers=headers), admin_client)

    assert event["headers"]["user-agent"] == "Stripe/1.0"
    assert event["headers"]["x-request-id"] == "req_42"
    assert event["headers"]["x-tag"] == "a, b"


async def test_hop_by_hop_headers_are_dropped(
    client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint = await create_endpoint(admin_client)

    response = await client.post(
        url(endpoint), content=chunks(b"a", b"b"), headers={"Connection": "keep-alive"}
    )

    assert response.request.headers["transfer-encoding"] == "chunked"
    event = await accepted(response, admin_client)
    assert "connection" not in event["headers"]
    assert "transfer-encoding" not in event["headers"]


# Query


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("?source=stripe&tag=a&tag=b", {"source": ["stripe"], "tag": ["a", "b"]}),
        (
            "?access_token=abc&API_KEY=def&page=2",
            {"access_token": ["[REDACTED]"], "API_KEY": ["[REDACTED]"], "page": ["2"]},
        ),
        ("?x=a%00b", {"x": ["a�b"]}),
        ("", {}),
    ],
)
async def test_query_parameters(
    client: AsyncClient, admin_client: AsyncClient, query: str, expected: dict[str, list[str]]
) -> None:
    endpoint = await create_endpoint(admin_client)

    response = await client.post(url(endpoint) + query)

    assert (await accepted(response, admin_client))["query_params"] == expected


# Source IP


async def test_source_ip_is_the_peer_not_the_forwarded_header(
    app: FastAPI, admin_client: AsyncClient
) -> None:
    endpoint = await create_endpoint(admin_client)
    transport = ASGITransport(app=app, client=("203.0.113.7", 5000))

    async with AsyncClient(transport=transport, base_url="http://test") as sender:
        response = await sender.post(url(endpoint), headers={"X-Forwarded-For": "198.51.100.1"})

    event = await accepted(response, admin_client)
    assert event["source_ip"] == "203.0.113.7"
    assert event["headers"]["x-forwarded-for"] == "198.51.100.1"


# Transactions and races


async def test_revoked_while_the_body_is_being_received(
    client: AsyncClient, admin_client: AsyncClient, app: FastAPI
) -> None:
    endpoint = await create_endpoint(admin_client)
    connections_in_use: list[int] = []

    async def body() -> AsyncIterator[bytes]:
        yield b"first half, "
        # The server asks for the body only after the token lookup.
        connections_in_use.append(app.state.engine.pool.checkedout())
        await set_status(admin_client, endpoint, "revoked")
        yield b"second half"

    response = await client.post(url(endpoint), content=body())

    assert_problem(response, 404)
    assert await count_events(app) == 0
    # No pooled connection is held while waiting for the sender.
    assert connections_in_use == [0]


async def test_ingest_waits_for_an_uncommitted_revoke(
    client: AsyncClient, admin_client: AsyncClient, app: FastAPI
) -> None:
    """Forces the dangerous interleaving: the revoke holds the row lock when ingest stores."""
    endpoint = await create_endpoint(admin_client)

    async with app.state.sessionmaker() as session:
        row = await session.get(IngestEndpoint, UUID(endpoint["id"]), with_for_update=True)
        row.status = EndpointStatus.REVOKED
        row.revoked_at = func.now()
        await session.flush()

        # The lookup (a plain SELECT) still sees `active`; the store must block.
        request = asyncio.create_task(client.post(url(endpoint), content=b"x"))
        done, _ = await asyncio.wait({request}, timeout=0.5)
        assert not done, "ingest did not wait for the row lock"
        await session.commit()

    assert_problem(await request, 404)
    assert await count_events(app) == 0


async def test_concurrent_ingest_and_revoke(
    client: AsyncClient, admin_client: AsyncClient, app: FastAPI
) -> None:
    for _ in range(10):
        endpoint = await create_endpoint(admin_client)
        before = await count_events(app)

        ingested, _ = await asyncio.gather(
            client.post(url(endpoint), content=b"x"),
            set_status(admin_client, endpoint, "revoked"),
        )

        assert ingested.status_code in (202, 404)
        assert await count_events(app) == before + (ingested.status_code == 202)
        assert_problem(await client.post(url(endpoint), content=b"x"), 404)


# Token hygiene


@pytest.mark.usefixtures("small_limit")
async def test_responses_never_echo_the_token(
    client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint = await create_endpoint(admin_client)
    token = endpoint["token"]

    ok = await client.post(url(endpoint))
    too_large = await client.post(url(endpoint), content=b"x" * 2048)
    await set_status(admin_client, endpoint, "disabled")
    not_found = await client.post(url(endpoint))

    assert ok.status_code == 202
    assert token not in ok.text
    assert token not in str(ok.headers)
    for response, status in ((too_large, 413), (not_found, 404)):
        assert_problem(response, status)
        assert token not in response.text
        assert response.json()["instance"] == "/ingest/[REDACTED]"


@pytest.fixture
async def server_url(app: FastAPI) -> AsyncIterator[str]:
    """The application behind a real Uvicorn: real HTTP parsing and a real access log."""
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=0,
        # The test already runs the lifespan; `log_config=None` keeps pytest's log capture.
        lifespan="off",
        log_config=None,
        proxy_headers=False,
        ws="none",
    )
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve())
    # Uvicorn exposes a flag, not an event, so poll it.
    while not server.started:  # noqa: ASYNC110
        await asyncio.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    await task


async def test_token_and_query_are_not_logged(
    server_url: str, admin_client: AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    endpoint = await create_endpoint(admin_client)
    caplog.set_level(logging.DEBUG)

    async with AsyncClient(base_url=server_url) as sender:
        first = await sender.post(f"{url(endpoint)}?api_key=q-secret", content=b"x")
        second = await sender.post("/ingest/unknown-token-xyz", content=b"x")
        # With WebSocket support on, Uvicorn logs the path of an upgrade outside the access log.
        upgrade = await sender.get(
            url(endpoint), headers={"Connection": "Upgrade", "Upgrade": "websocket"}
        )
        doubled = await sender.post(f"{server_url}/{url(endpoint)}")
        trailing = await sender.post(f"{url(endpoint)}/")

    assert (first.status_code, second.status_code, upgrade.status_code) == (202, 404, 405)
    # httpx and httpcore are the test's sender, not the API process.
    records = [r for r in caplog.records if not r.name.startswith(("httpx", "httpcore"))]
    logged = "\n".join(f"{r.getMessage()} {r.__dict__}" for r in records)
    for secret in (endpoint["token"], "q-secret", "unknown-token-xyz"):
        assert secret not in logged
    access = [r.getMessage() for r in records if r.name == "uvicorn.access"]
    assert (doubled.status_code, trailing.status_code) == (404, 404)
    assert len(access) == 5
    assert all("/ingest/[REDACTED] HTTP/1.1" in line for line in access)
