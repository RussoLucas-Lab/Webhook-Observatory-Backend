"""Signature verification at ingest. Scenarios of the `signature-verification` capability."""

import hashlib
import hmac
import json
import logging
from collections.abc import AsyncIterator
from typing import Any

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import text

from tests.integration.destination_helpers import create as create_destination
from tests.integration.destination_helpers import create_project, listed
from tests.integration.test_ingest import (
    BINARY,
    LIMIT,
    accepted,
    assert_problem,
    chunks,
    count_events,
    server_url,  # noqa: F401  (fixture)
    set_status,
    small_limit,  # noqa: F401  (fixture)
    stored_body,
    url,
)

API = "/api/v1"
SECRET = "whsec-test-123"  # noqa: S105  (fake)
NEW_SECRET = "whsec-new-222"  # noqa: S105  (fake)
BODY = b'{"type":"payment.succeeded"}'
SIGNATURE = "485030f49362e3fd1564e7e710c659ae1d44dd077887f4c249ad66a7234304fb"
EMPTY_BODY_SIGNATURE = "8c231f17186bbe653b221d9af1ee9c919b95942819da298d5012b0d986bd281b"
WRONG = "deadbeef" * 8


def sign(secret: str, body: bytes, *, prefix: bool = False, upper: bool = False) -> str:
    digest = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    if upper:
        digest = digest.upper()
    return f"sha256={digest}" if prefix else digest


def signed(body: bytes = BODY, secret: str = SECRET) -> dict[str, str]:
    return {"X-Signature": sign(secret, body)}


async def create_endpoint(
    admin: AsyncClient, project_id: str | None = None, **body: Any
) -> dict[str, Any]:
    project_id = project_id or await create_project(admin)
    response = await admin.post(
        f"{API}/projects/{project_id}/endpoints", json={"name": "Stripe"} | body
    )
    assert response.status_code == 201, response.text
    return response.json()


async def signed_endpoint(
    admin: AsyncClient, project_id: str | None = None, **body: Any
) -> dict[str, Any]:
    return await create_endpoint(admin, project_id, **({"signature_secret": SECRET} | body))


async def patch(admin: AsyncClient, endpoint: dict[str, Any], **body: Any) -> None:
    response = await admin.patch(f"{API}/endpoints/{endpoint['id']}", json=body)
    assert response.status_code == 200, response.text


async def linked_destination(
    admin: AsyncClient, project_id: str, endpoint: dict[str, Any]
) -> dict[str, Any]:
    destination = await create_destination(admin, project_id)
    response = await admin.put(f"{API}/endpoints/{endpoint['id']}/destinations/{destination['id']}")
    assert response.is_success, response.text
    return destination


async def count_deliveries(app: FastAPI) -> int:
    async with app.state.engine.connect() as connection:
        return await connection.scalar(text("SELECT count(*) FROM deliveries"))


async def assert_rejected(response: Response, app: FastAPI) -> None:
    assert_problem(response, 401)
    assert await count_events(app) == 0


# Accepted


async def test_valid_signature_is_accepted(client: AsyncClient, admin_client: AsyncClient) -> None:
    endpoint = await signed_endpoint(admin_client)

    response = await client.post(url(endpoint), content=BODY, headers={"X-Signature": SIGNATURE})

    assert set(response.json()) == {"event_id", "status", "received_at"}
    event = await accepted(response, admin_client)
    assert await stored_body(admin_client, event) == BODY


@pytest.mark.parametrize(
    "options", [{"prefix": True}, {"upper": True}], ids=["prefix", "upper-case"]
)
async def test_accepted_signature_forms(
    client: AsyncClient, admin_client: AsyncClient, options: dict[str, bool]
) -> None:
    endpoint = await signed_endpoint(admin_client)
    headers = {"X-Signature": sign(SECRET, BODY, **options)}

    response = await client.post(url(endpoint), content=BODY, headers=headers)

    assert response.status_code == 202, response.text


async def test_header_name_is_case_insensitive(
    client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint = await signed_endpoint(admin_client, signature_header="X-Hub-Signature-256")
    headers = {"x-hub-signature-256": sign(SECRET, BODY, prefix=True)}

    response = await client.post(url(endpoint), content=BODY, headers=headers)

    assert response.status_code == 202, response.text


async def test_empty_body(client: AsyncClient, admin_client: AsyncClient) -> None:
    endpoint = await signed_endpoint(admin_client)

    response = await client.post(url(endpoint), headers={"X-Signature": EMPTY_BODY_SIGNATURE})

    assert (await accepted(response, admin_client))["body_size"] == 0


async def test_signed_event_is_queued_for_delivery(
    client: AsyncClient, admin_client: AsyncClient, fake_dns: list[str]
) -> None:
    project_id = await create_project(admin_client)
    endpoint = await signed_endpoint(admin_client, project_id)
    destination = await linked_destination(admin_client, project_id, endpoint)

    response = await client.post(url(endpoint), content=BODY, headers=signed())

    event_id = response.json()["event_id"]
    deliveries = await listed(admin_client, f"{API}/deliveries?event_id={event_id}")
    assert [(d["destination_id"], d["status"]) for d in deliveries] == [
        (destination["id"], "pending")
    ]


# Raw bytes


async def test_signature_is_over_the_raw_bytes(
    client: AsyncClient, admin_client: AsyncClient, app: FastAPI
) -> None:
    endpoint = await signed_endpoint(admin_client)
    body = b'{ "b":1,  "a" :2 }'
    json_type = {"Content-Type": "application/json"}

    for reserialised in (b'{"a":2,"b":1}', json.dumps(json.loads(body)).encode()):
        headers = json_type | signed(reserialised)
        await assert_rejected(await client.post(url(endpoint), content=body, headers=headers), app)

    response = await client.post(url(endpoint), content=body, headers=json_type | signed(body))
    event = await accepted(response, admin_client)
    assert await stored_body(admin_client, event) == body


async def test_binary_body(client: AsyncClient, admin_client: AsyncClient) -> None:
    endpoint = await signed_endpoint(admin_client)
    headers = {"Content-Type": "application/octet-stream"} | signed(BINARY)

    response = await client.post(url(endpoint), content=BINARY, headers=headers)

    assert response.status_code == 202, response.text


async def test_query_string_and_content_type_are_not_signed(
    client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint = await signed_endpoint(admin_client)

    response = await client.post(
        url(endpoint) + "?source=stripe",
        content=BODY,
        headers={"Content-Type": "text/plain"} | signed(),
    )

    assert response.status_code == 202, response.text


# Rejected


@pytest.mark.parametrize(
    ("body", "headers"),
    [
        (BODY, []),
        (BODY, [("X-Signature", sign("whsec-other-999", BODY))]),
        (b'{"amount":9000}', [("X-Signature", sign(SECRET, b'{"amount":10}'))]),
        (BODY, [("X-Signature", "")]),
        (BODY, [("X-Signature", "sha256=")]),
        (BODY, [("X-Signature", "not-hex")]),
        (BODY, [("X-Signature", SIGNATURE[:63])]),
        (BODY, [("X-Signature", SIGNATURE + "00")]),
        (BODY, [("X-Signature", "sha1=" + SIGNATURE)]),
        (BODY, [(b"X-Signature", SIGNATURE[:63].encode() + b"\xe9")]),
        (BODY, [("X-Signature", SIGNATURE), ("X-Signature", WRONG)]),
        (BODY, [("X-Signature", SIGNATURE), ("x-signature", SIGNATURE)]),
        (BODY, [("X-Other-Signature", SIGNATURE)]),
    ],
    ids=[
        "missing",
        "other-secret",
        "changed-body",
        "empty",
        "prefix-only",
        "not-hex",
        "63-digits",
        "66-digits",
        "sha1",
        "non-ascii",
        "repeated",
        "repeated-valid",
        "other-header",
    ],
)
async def test_rejected_requests(
    client: AsyncClient,
    admin_client: AsyncClient,
    app: FastAPI,
    body: bytes,
    headers: list[tuple[Any, Any]],
) -> None:
    endpoint = await signed_endpoint(admin_client)

    response = await client.post(url(endpoint), content=body, headers=headers)

    await assert_rejected(response, app)
    assert response.json()["title"] == "Unauthorized"


async def test_rejection_stores_no_event_and_no_delivery(
    client: AsyncClient, admin_client: AsyncClient, app: FastAPI, fake_dns: list[str]
) -> None:
    project_id = await create_project(admin_client)
    endpoint = await signed_endpoint(admin_client, project_id)
    await linked_destination(admin_client, project_id, endpoint)

    response = await client.post(url(endpoint), content=BODY, headers={"X-Signature": WRONG})

    await assert_rejected(response, app)
    assert await listed(admin_client, f"{API}/events?endpoint_id={endpoint['id']}") == []
    assert await count_deliveries(app) == 0


async def test_rejections_are_identical(client: AsyncClient, admin_client: AsyncClient) -> None:
    endpoint = await signed_endpoint(admin_client)
    variants: list[list[tuple[str, str]]] = [
        [],
        [("X-Signature", "not-hex")],
        [("X-Signature", WRONG)],
        [("X-Signature", SIGNATURE), ("X-Signature", SIGNATURE)],
    ]

    responses = [
        await client.post(url(endpoint), content=BODY, headers=headers) for headers in variants
    ]

    assert {response.status_code for response in responses} == {401}
    assert len({response.content for response in responses}) == 1
    assert len({response.headers["content-type"] for response in responses}) == 1
    assert all("www-authenticate" not in response.headers for response in responses)


async def test_admin_key_is_not_a_signature(admin_client: AsyncClient, app: FastAPI) -> None:
    endpoint = await signed_endpoint(admin_client)

    # `admin_client` sends `Authorization: Bearer <ADMIN_API_KEY>`.
    await assert_rejected(await admin_client.post(url(endpoint), content=BODY), app)


# No secret


async def test_endpoint_without_a_secret_is_not_verified(
    client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint = await create_endpoint(admin_client)

    unsigned = await client.post(url(endpoint), content=BODY)
    bogus = await client.post(
        url(endpoint), content=BODY, headers={"X-Signature": "not-a-real-signature"}
    )
    full = await client.post(url(endpoint), content=BODY, headers={"X-Signature": SIGNATURE})

    assert unsigned.status_code == 202, unsigned.text
    event = await accepted(bogus, admin_client)
    assert event["headers"]["x-signature"] == "not-a-real-signature"
    assert (await accepted(full, admin_client))["headers"]["x-signature"] == SIGNATURE


# Order of the checks


async def test_unknown_token_ignores_the_signature(client: AsyncClient) -> None:
    path = "/ingest/not-a-real-token"

    with_header = await client.post(path, content=BODY, headers={"X-Signature": SIGNATURE})
    without = await client.post(path, content=BODY)

    assert_problem(with_header, 404)
    assert with_header.content == without.content


async def test_disabled_and_revoked_signed_endpoints_are_indistinguishable(
    client: AsyncClient, admin_client: AsyncClient, app: FastAPI
) -> None:
    disabled = await signed_endpoint(admin_client)
    revoked = await signed_endpoint(admin_client)
    await set_status(admin_client, disabled, "disabled")
    await set_status(admin_client, revoked, "revoked")
    paths = [url(disabled), url(revoked), "/ingest/not-a-real-token"]

    responses = [
        await client.post(path, content=BODY, headers=headers)
        for path in paths
        for headers in ({"X-Signature": SIGNATURE}, {"X-Signature": WRONG}, {})
    ]

    assert len(responses) == 9
    assert {response.status_code for response in responses} == {404}
    assert len({response.content for response in responses}) == 1
    assert len({response.headers["content-type"] for response in responses}) == 1
    assert await count_events(app) == 0


@pytest.mark.usefixtures("small_limit")
async def test_size_limit_comes_before_the_signature(
    client: AsyncClient, admin_client: AsyncClient, app: FastAPI
) -> None:
    endpoint = await signed_endpoint(admin_client)
    body = b"x" * 2048

    for headers in ({}, signed(body)):
        assert_problem(await client.post(url(endpoint), content=body, headers=headers), 413)
    assert await count_events(app) == 0


@pytest.mark.usefixtures("small_limit")
async def test_body_of_exactly_the_limit_is_verified(
    client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint = await signed_endpoint(admin_client)
    body = b"x" * LIMIT

    good = await client.post(url(endpoint), content=body, headers=signed(body))
    bad = await client.post(url(endpoint), content=body, headers={"X-Signature": WRONG})

    assert (good.status_code, bad.status_code) == (202, 401)


async def test_other_method_on_a_signed_endpoint(
    client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint = await signed_endpoint(admin_client)

    assert_problem(await client.get(url(endpoint)), 405)


# Settings changes


async def test_setting_a_secret_turns_verification_on(
    client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint = await create_endpoint(admin_client)
    before = await accepted(await client.post(url(endpoint), content=BODY), admin_client)

    await patch(admin_client, endpoint, signature_secret=SECRET)

    assert_problem(await client.post(url(endpoint), content=BODY), 401)
    assert (await client.post(url(endpoint), content=BODY, headers=signed())).status_code == 202
    assert (await admin_client.get(f"{API}/events/{before['id']}")).json() == before


async def test_replaced_secret_is_rejected_at_once(
    client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint = await signed_endpoint(admin_client)

    await patch(admin_client, endpoint, signature_secret=NEW_SECRET)

    old = await client.post(url(endpoint), content=BODY, headers=signed())
    new = await client.post(url(endpoint), content=BODY, headers=signed(secret=NEW_SECRET))
    assert (old.status_code, new.status_code) == (401, 202)


async def test_removing_the_secret_turns_verification_off(
    client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint = await signed_endpoint(admin_client)

    await patch(admin_client, endpoint, signature_secret=None)

    assert (await client.post(url(endpoint), content=BODY)).status_code == 202


async def test_changing_the_header_name(client: AsyncClient, admin_client: AsyncClient) -> None:
    endpoint = await signed_endpoint(admin_client)

    await patch(admin_client, endpoint, signature_header="X-Hub-Signature-256")

    old = await client.post(url(endpoint), content=BODY, headers=signed())
    new = await client.post(url(endpoint), content=BODY, headers={"X-Hub-Signature-256": SIGNATURE})
    assert (old.status_code, new.status_code) == (401, 202)


async def test_secret_set_while_the_body_is_being_received(
    client: AsyncClient, admin_client: AsyncClient, app: FastAPI
) -> None:
    endpoint = await create_endpoint(admin_client)

    async def body() -> AsyncIterator[bytes]:
        yield b"first half, "
        # The server asks for the body only after the token lookup.
        await patch(admin_client, endpoint, signature_secret=SECRET)
        yield b"second half"

    await assert_rejected(await client.post(url(endpoint), content=body()), app)


async def test_stored_events_can_be_replayed_after_a_secret_is_set(
    client: AsyncClient, admin_client: AsyncClient, fake_dns: list[str]
) -> None:
    project_id = await create_project(admin_client)
    endpoint = await create_endpoint(admin_client, project_id)
    destination = await create_destination(admin_client, project_id)
    event = await accepted(await client.post(url(endpoint), content=BODY), admin_client)

    await patch(admin_client, endpoint, signature_secret=SECRET)
    response = await admin_client.post(
        f"{API}/events/{event['id']}/replay", json={"destination_id": destination["id"]}
    )

    assert response.status_code == 201, response.text


# Fail closed


async def test_unreadable_secret_fails_closed_until_re_entered(
    client: AsyncClient,
    admin_client: AsyncClient,
    app: FastAPI,
    caplog: pytest.LogCaptureFixture,
) -> None:
    endpoint = await signed_endpoint(admin_client)
    # The same secret, encrypted under another key.
    other = Fernet(Fernet.generate_key()).encrypt(SECRET.encode())
    async with app.state.engine.begin() as connection:
        await connection.execute(
            text("UPDATE ingest_endpoints SET signature_secret_encrypted = :value WHERE id = :id"),
            {"value": other, "id": endpoint["id"]},
        )

    response = await client.post(url(endpoint), content=BODY, headers=signed())

    assert_problem(response, 500)
    assert response.json()["instance"] == "/ingest/[REDACTED]"
    assert await count_events(app) == 0
    [record] = [r for r in caplog.records if r.getMessage() == "ingest.signature_secret_unreadable"]
    assert str(record.endpoint_id) == endpoint["id"]

    await patch(admin_client, endpoint, signature_secret=SECRET)
    repaired = await client.post(url(endpoint), content=BODY, headers=signed())
    assert repaired.status_code == 202, repaired.text


# Nothing sensitive leaves


async def test_rejection_echoes_nothing(client: AsyncClient, admin_client: AsyncClient) -> None:
    secret = "whsec-s3cr3t-value"  # noqa: S105  (fake)
    endpoint = await signed_endpoint(admin_client, signature_secret=secret)

    response = await client.post(url(endpoint), content=BODY, headers={"X-Signature": WRONG})

    assert_problem(response, 401)
    assert response.json()["instance"] == "/ingest/[REDACTED]"
    for value in (secret, "deadbeef", sign(secret, BODY), endpoint["token"]):
        assert value not in response.text
        assert value not in str(response.headers)


async def test_nothing_sensitive_is_logged(
    server_url: str,  # noqa: F811
    admin_client: AsyncClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    secret = "whsec-s3cr3t-value"  # noqa: S105  (fake)
    endpoint = await signed_endpoint(admin_client, signature_secret=secret)
    caplog.set_level(logging.DEBUG)

    async with AsyncClient(base_url=server_url) as sender:
        good = await sender.post(url(endpoint), content=BODY, headers=signed(secret=secret))
        bad = await sender.post(url(endpoint), content=BODY, headers={"X-Signature": WRONG})

    assert (good.status_code, bad.status_code) == (202, 401)
    # httpx and httpcore are the test's sender, not the API process.
    records = [r for r in caplog.records if not r.name.startswith(("httpx", "httpcore"))]
    logged = "\n".join(f"{r.getMessage()} {r.__dict__}" for r in records)
    assert any(r.name == "uvicorn.access" for r in records)
    for value in (secret, "deadbeef", sign(secret, BODY), endpoint["token"]):
        assert value not in logged
    rejections = [r for r in records if r.getMessage().startswith("ingest.signature_rejected")]
    assert [(r.levelno, r.getMessage(), str(r.endpoint_id), r.reason) for r in rejections] == [
        (logging.INFO, "ingest.signature_rejected", endpoint["id"], "mismatch")
    ]


# Stored headers


async def test_signature_header_is_stored_truncated(
    client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint = await signed_endpoint(admin_client)

    response = await client.post(url(endpoint), content=BODY, headers={"X-Signature": SIGNATURE})

    event = await accepted(response, admin_client)
    assert event["headers"]["x-signature"] == "485030f4…"
    detail = await admin_client.get(f"{API}/events/{event['id']}")
    assert "485030f49362e3fd" not in detail.text


async def test_prefixed_signature_is_stored_truncated(
    client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint = await signed_endpoint(admin_client, signature_header="X-Hub-Signature-256")
    headers = {"X-Hub-Signature-256": sign(SECRET, BODY, prefix=True)}

    response = await client.post(url(endpoint), content=chunks(BODY), headers=headers)

    stored = (await accepted(response, admin_client))["headers"]["x-hub-signature-256"]
    assert len(stored) == 9
    assert stored.startswith("sha256=")
    assert stored.endswith("…")


async def test_sensitive_signature_header_is_fully_redacted(
    client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint = await signed_endpoint(admin_client, signature_header="X-Webhook-Secret-Signature")
    headers = {"X-Webhook-Secret-Signature": SIGNATURE}

    response = await client.post(url(endpoint), content=BODY, headers=headers)

    event = await accepted(response, admin_client)
    assert event["headers"]["x-webhook-secret-signature"] == "[REDACTED]"
