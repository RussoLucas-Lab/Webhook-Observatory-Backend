import asyncio
import hashlib
import logging
import re
from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import func, text

from app.config import Settings
from app.crypto import decrypt_secret
from app.endpoints.models import EndpointStatus, IngestEndpoint
from app.main import create_app

API = "/api/v1"
UNKNOWN_ID = "6f1c3a7e-0000-4000-8000-000000000000"
UNKNOWN = f"{API}/endpoints/{UNKNOWN_ID}"
SECRET = "whsec-s3cr3t-value"  # noqa: S105  (fake)
KEYS = {
    "id",
    "project_id",
    "name",
    "token_prefix",
    "status",
    "signature_header",
    "has_signature_secret",
    "event_id_header",
    "created_at",
    "updated_at",
    "revoked_at",
}


async def create_project(client: AsyncClient) -> str:
    response = await client.post(f"{API}/projects", json={"name": "Payments"})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def collection(project_id: str) -> str:
    return f"{API}/projects/{project_id}/endpoints"


def item(endpoint: dict[str, Any]) -> str:
    return f"{API}/endpoints/{endpoint['id']}"


async def create(
    client: AsyncClient, project_id: str | None = None, name: str = "Stripe", **body: Any
) -> dict[str, Any]:
    """The create response: the representation plus `token` and `ingest_url`."""
    project_id = project_id or await create_project(client)
    response = await client.post(collection(project_id), json={"name": name} | body)
    assert response.status_code == 201, response.text
    return response.json()


async def read(client: AsyncClient, endpoint: dict[str, Any]) -> dict[str, Any]:
    response = await client.get(item(endpoint))
    assert response.status_code == 200, response.text
    return response.json()


async def patch(client: AsyncClient, endpoint: dict[str, Any], body: dict[str, Any]) -> Response:
    return await client.patch(item(endpoint), json=body)


async def revoke(client: AsyncClient, endpoint: dict[str, Any]) -> Response:
    return await client.post(f"{item(endpoint)}/revoke")


async def listed(client: AsyncClient, project_id: str) -> list[dict[str, Any]]:
    response = await client.get(collection(project_id))
    assert response.status_code == 200, response.text
    return response.json()["items"]


def assert_problem(response: Response, status: int, field: str | None = None) -> None:
    assert response.status_code == status, response.text
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["status"] == status
    if field:
        assert field in [error["loc"][-1] for error in response.json()["errors"]]


# Representation


async def test_response_shape(admin_client: AsyncClient) -> None:
    body = await read(admin_client, await create(admin_client))

    assert set(body) == KEYS
    for field in ("created_at", "updated_at"):
        assert datetime.fromisoformat(body[field]).utcoffset() == timedelta(0)
    assert body["status"] == "active"
    assert body["revoked_at"] is None
    assert body["signature_header"] == "X-Signature"
    assert body["has_signature_secret"] is False
    assert body["event_id_header"] is None


async def test_response_shape_with_an_event_id_header(admin_client: AsyncClient) -> None:
    created = await create(admin_client, event_id_header="X-GitHub-Delivery")

    body = await read(admin_client, created)

    assert set(body) == KEYS
    assert body["event_id_header"] == "X-GitHub-Delivery"
    assert await listed(admin_client, created["project_id"]) == [body]


async def test_response_shape_with_a_signature_secret(admin_client: AsyncClient) -> None:
    created = await create(
        admin_client, signature_secret=SECRET, signature_header="X-Hub-Signature-256"
    )

    body = await read(admin_client, created)

    assert set(body) == KEYS
    assert body["has_signature_secret"] is True
    assert body["signature_header"] == "X-Hub-Signature-256"


# Create


async def test_create_returns_token_and_ingest_url(admin_client: AsyncClient) -> None:
    project_id = await create_project(admin_client)

    response = await admin_client.post(collection(project_id), json={"name": "Stripe"})

    assert response.status_code == 201
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert set(body) == KEYS | {"token", "ingest_url"}
    assert body["project_id"] == project_id
    assert body["name"] == "Stripe"
    assert body["status"] == "active"
    assert body["revoked_at"] is None
    assert body["created_at"] == body["updated_at"]
    assert re.fullmatch(r"[A-Za-z0-9_-]{43,}", body["token"])
    assert body["ingest_url"] == f"http://localhost:8000/ingest/{body['token']}"
    assert body["token_prefix"] == body["token"][:8]
    assert body["signature_header"] == "X-Signature"
    assert body["has_signature_secret"] is False
    assert body["event_id_header"] is None


@pytest.mark.parametrize("header", ["X-GitHub-Delivery", None, "h" * 100])
async def test_create_with_an_event_id_header(
    admin_client: AsyncClient, header: str | None
) -> None:
    body = await create(admin_client, event_id_header=header)

    assert set(body) == KEYS | {"token", "ingest_url"}
    assert body["event_id_header"] == header


@pytest.mark.parametrize(
    ("settings_sent", "has_secret", "header"),
    [
        (
            {"signature_secret": SECRET, "signature_header": "X-Hub-Signature-256"},
            True,
            "X-Hub-Signature-256",
        ),
        ({"signature_secret": SECRET}, True, "X-Signature"),
        ({"signature_secret": None}, False, "X-Signature"),
        ({"signature_secret": "s" * 255}, True, "X-Signature"),
    ],
    ids=["secret-and-header", "secret-only", "null-secret", "maximum-length"],
)
async def test_create_with_signature_settings(
    admin_client: AsyncClient, settings_sent: dict[str, Any], has_secret: bool, header: str
) -> None:
    body = await create(admin_client, **settings_sent)

    assert set(body) == KEYS | {"token", "ingest_url"}
    assert body["has_signature_secret"] is has_secret
    assert body["signature_header"] == header


@pytest.fixture
async def proxied_client(
    app: FastAPI, test_database_url: str, auth_headers: dict[str, str]
) -> AsyncIterator[AsyncClient]:
    """An application whose public URL differs from the one the client calls."""
    settings = Settings(
        app_env="test",
        database_url=test_database_url,
        public_base_url="https://hooks.example.com/",
    )
    # `app` is requested for its migrated database and truncation.
    other = create_app(settings)
    async with (
        other.router.lifespan_context(other),
        AsyncClient(
            transport=ASGITransport(app=other), base_url="http://test", headers=auth_headers
        ) as http,
    ):
        yield http


async def test_ingest_url_uses_the_public_base_url(proxied_client: AsyncClient) -> None:
    body = await create(proxied_client)

    assert body["ingest_url"] == f"https://hooks.example.com/ingest/{body['token']}"


async def test_tokens_are_unique_per_endpoint(admin_client: AsyncClient) -> None:
    project_id = await create_project(admin_client)

    first = await create(admin_client, project_id)
    second = await create(admin_client, project_id)

    assert first["id"] != second["id"]
    assert first["token"] != second["token"]


async def test_name_of_maximum_length(admin_client: AsyncClient) -> None:
    await create(admin_client, name="n" * 120)


async def count_endpoints(app: FastAPI) -> int:
    async with app.state.engine.connect() as connection:
        return await connection.scalar(text("SELECT count(*) FROM ingest_endpoints"))


async def test_create_in_unknown_project(admin_client: AsyncClient, app: FastAPI) -> None:
    response = await admin_client.post(collection(UNKNOWN_ID), json={"name": "Stripe"})

    assert_problem(response, 404)
    assert await count_endpoints(app) == 0


async def test_create_with_malformed_project_id(admin_client: AsyncClient) -> None:
    response = await admin_client.post(collection("not-a-uuid"), json={"name": "Stripe"})

    assert_problem(response, 422, "project_id")


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({}, "name"),
        ({"name": ""}, "name"),
        ({"name": None}, "name"),
        ({"name": "n" * 121}, "name"),
        ({"name": "Stripe", "token": "my-own-token"}, "token"),
        ({"name": "Stripe", "status": "disabled"}, "status"),
        ({"name": "Stripe", "has_signature_secret": True}, "has_signature_secret"),
        ({"name": "Stripe", "signature_secret": ""}, "signature_secret"),
        ({"name": "Stripe", "signature_secret": "s" * 256}, "signature_secret"),
        ({"name": "Stripe", "signature_secret": "line1\r\nline2"}, "signature_secret"),
        ({"name": "Stripe", "signature_secret": 12345}, "signature_secret"),
        ({"name": "Stripe", "signature_header": ""}, "signature_header"),
        ({"name": "Stripe", "signature_header": "X Signature"}, "signature_header"),
        ({"name": "Stripe", "signature_header": "X-Sig:"}, "signature_header"),
        ({"name": "Stripe", "signature_header": "X-Sig\n"}, "signature_header"),
        ({"name": "Stripe", "signature_header": None}, "signature_header"),
        ({"name": "Stripe", "signature_header": "h" * 101}, "signature_header"),
        ({"name": "Stripe", "event_id_header": ""}, "event_id_header"),
        ({"name": "Stripe", "event_id_header": "X Event Id"}, "event_id_header"),
        ({"name": "Stripe", "event_id_header": "X-Event-Id:"}, "event_id_header"),
        ({"name": "Stripe", "event_id_header": 12345}, "event_id_header"),
        ({"name": "Stripe", "event_id_header": "h" * 101}, "event_id_header"),
        ({"name": "Stripe", "event_id_header": "Authorization"}, "event_id_header"),
        ({"name": "Stripe", "event_id_header": "cookie"}, "event_id_header"),
        ({"name": "Stripe", "event_id_header": "X-Api-Key"}, "event_id_header"),
        ({"name": "Stripe", "event_id_header": "X-Webhook-Token"}, "event_id_header"),
        ({"name": "Stripe", "event_id_header": "X_Client_Secret"}, "event_id_header"),
        ({"name": "Stripe", "event_id_header": "X-Session-Id"}, "event_id_header"),
        ({"name": "Stripe", "event_id_header": "x-signature"}, "event_id_header"),
        (
            {
                "name": "GitHub",
                "signature_header": "X-Hub-Signature-256",
                "event_id_header": "X-Hub-Signature-256",
            },
            "event_id_header",
        ),
    ],
)
async def test_invalid_create_stores_nothing(
    admin_client: AsyncClient, app: FastAPI, body: dict[str, Any], field: str
) -> None:
    project_id = await create_project(admin_client)

    assert_problem(await admin_client.post(collection(project_id), json=body), 422, field)

    assert await count_endpoints(app) == 0


# Secrecy


async def test_token_is_absent_from_later_responses(admin_client: AsyncClient) -> None:
    project_id = await create_project(admin_client)
    created = await create(admin_client, project_id)
    token = created["token"]

    responses = [
        await admin_client.get(item(created)),
        await admin_client.get(collection(project_id)),
        await patch(admin_client, created, {"name": "Renamed"}),
        await revoke(admin_client, created),
    ]

    for response in responses:
        assert response.status_code == 200
        assert token not in response.text
        assert hashlib.sha256(token.encode()).hexdigest() not in response.text
        for member in ('"token"', '"ingest_url"', '"token_hash"'):
            assert member not in response.text


async def test_database_holds_only_the_hash(admin_client: AsyncClient, app: FastAPI) -> None:
    created = await create(admin_client)
    token = created["token"]

    async with app.state.engine.connect() as connection:
        row = (await connection.execute(text("SELECT * FROM ingest_endpoints"))).mappings().one()

    assert all(token not in str(value) for value in row.values())
    assert row["token_hash"] == hashlib.sha256(token.encode()).hexdigest()


async def test_token_is_not_logged(
    admin_client: AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    project_id = await create_project(admin_client)
    caplog.set_level(logging.DEBUG)
    # The app caps this logger. Here it is the test client's, and proves capture works.
    caplog.set_level(logging.DEBUG, logger="httpx")

    created = await create(admin_client, project_id)

    logged = "\n".join(f"{record.getMessage()} {record.__dict__}" for record in caplog.records)
    assert caplog.records
    assert created["token"] not in logged


# Signature secret: write-only and encrypted


async def stored_secret(app: FastAPI, endpoint: dict[str, Any]) -> bytes | None:
    query = text("SELECT signature_secret_encrypted FROM ingest_endpoints WHERE id = :id")
    async with app.state.engine.connect() as connection:
        return await connection.scalar(query, {"id": endpoint["id"]})


async def test_secret_is_never_returned(admin_client: AsyncClient) -> None:
    project_id = await create_project(admin_client)
    created = await admin_client.post(
        collection(project_id), json={"name": "Stripe", "signature_secret": SECRET}
    )
    endpoint = created.json()

    responses = [
        await admin_client.get(item(endpoint)),
        await admin_client.get(collection(project_id)),
        await patch(admin_client, endpoint, {"name": "Renamed"}),
        await revoke(admin_client, endpoint),
    ]

    for response in [created, *responses]:
        assert response.is_success
        assert SECRET not in response.text
        assert '"signature_secret' not in response.text
        assert '"has_signature_secret":true' in response.text


async def test_secret_is_stored_encrypted(admin_client: AsyncClient, app: FastAPI) -> None:
    first = await create(admin_client, signature_secret=SECRET)
    second = await create(admin_client, signature_secret=SECRET)

    async with app.state.engine.connect() as connection:
        rows = (await connection.execute(text("SELECT * FROM ingest_endpoints"))).mappings().all()

    assert all(SECRET not in str(value) for row in rows for value in row.values())
    stored = [await stored_secret(app, endpoint) for endpoint in (first, second)]
    assert [decrypt_secret(value) for value in stored] == [SECRET, SECRET]
    # Fernet uses a random IV: equal secrets do not give equal ciphertexts.
    assert stored[0] != stored[1]


async def test_secret_is_not_logged(
    admin_client: AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    project_id = await create_project(admin_client)
    caplog.set_level(logging.DEBUG)
    # The app caps this logger. Here it is the test client's, and proves capture works.
    caplog.set_level(logging.DEBUG, logger="httpx")

    created = await create(admin_client, project_id, signature_secret=SECRET)
    await patch(admin_client, created, {"signature_secret": "whsec-n3w-s3cr3t"})

    logged = "\n".join(f"{record.getMessage()} {record.__dict__}" for record in caplog.records)
    assert caplog.records
    assert SECRET not in logged
    assert "whsec-n3w-s3cr3t" not in logged


async def test_rejected_secret_is_not_echoed(admin_client: AsyncClient) -> None:
    project_id = await create_project(admin_client)

    response = await admin_client.post(
        collection(project_id),
        json={"name": "Stripe", "signature_secret": "s3cr3t-with\nnewline"},
    )

    assert_problem(response, 422, "signature_secret")
    assert "s3cr3t-with" not in response.text


# Get


async def test_get_returns_the_endpoint(admin_client: AsyncClient) -> None:
    created = await create(admin_client)

    body = await read(admin_client, created)

    assert body == {key: created[key] for key in KEYS}


async def test_revoked_endpoint_is_still_readable(admin_client: AsyncClient) -> None:
    created = await create(admin_client)
    await revoke(admin_client, created)

    body = await read(admin_client, created)

    assert body["status"] == "revoked"
    assert body["revoked_at"] is not None


async def test_get_unknown_endpoint(admin_client: AsyncClient) -> None:
    assert_problem(await admin_client.get(UNKNOWN), 404)


async def test_get_malformed_id(admin_client: AsyncClient) -> None:
    assert_problem(await admin_client.get(f"{API}/endpoints/not-a-uuid"), 422, "endpoint_id")


# List


async def test_list_is_newest_first_and_scoped_to_the_project(admin_client: AsyncClient) -> None:
    project_id = await create_project(admin_client)
    ids = [(await create(admin_client, project_id, name))["id"] for name in "ABC"]
    await create(admin_client, name="X")

    body = (await admin_client.get(collection(project_id))).json()

    assert [endpoint["id"] for endpoint in body["items"]] == ids[::-1]
    assert body["next_cursor"] is None


async def test_list_includes_every_status(admin_client: AsyncClient) -> None:
    project_id = await create_project(admin_client)
    active = await create(admin_client, project_id)
    disabled = await create(admin_client, project_id)
    revoked = await create(admin_client, project_id)
    await patch(admin_client, disabled, {"status": "disabled"})
    await revoke(admin_client, revoked)

    statuses = {e["id"]: e["status"] for e in await listed(admin_client, project_id)}

    assert statuses == {
        active["id"]: "active",
        disabled["id"]: "disabled",
        revoked["id"]: "revoked",
    }


async def test_list_of_empty_project(admin_client: AsyncClient) -> None:
    response = await admin_client.get(collection(await create_project(admin_client)))

    assert response.status_code == 200
    assert response.json() == {"items": [], "next_cursor": None}


async def test_walking_pages(admin_client: AsyncClient) -> None:
    project_id = await create_project(admin_client)
    ids = [(await create(admin_client, project_id))["id"] for _ in range(5)]

    pages: list[list[str]] = []
    params: dict[str, Any] = {"limit": 2}
    while True:
        body = (await admin_client.get(collection(project_id), params=params)).json()
        pages.append([endpoint["id"] for endpoint in body["items"]])
        if body["next_cursor"] is None:
            break
        params["cursor"] = body["next_cursor"]

    assert [len(page) for page in pages] == [2, 2, 1]
    assert [endpoint_id for page in pages for endpoint_id in page] == ids[::-1]


async def test_list_with_invalid_limit(admin_client: AsyncClient) -> None:
    url = collection(await create_project(admin_client))

    assert_problem(await admin_client.get(url, params={"limit": 0}), 422, "limit")


async def test_list_of_unknown_project(admin_client: AsyncClient) -> None:
    assert_problem(await admin_client.get(collection(UNKNOWN_ID)), 404)


async def test_list_with_malformed_project_id(admin_client: AsyncClient) -> None:
    assert_problem(await admin_client.get(collection("not-a-uuid")), 422, "project_id")


# Patch


async def test_rename_bumps_updated_at_only(admin_client: AsyncClient) -> None:
    created = await create(admin_client)
    before = await read(admin_client, created)

    response = await patch(admin_client, created, {"name": "Stripe live"})

    assert response.status_code == 200
    after = response.json()
    assert after["name"] == "Stripe live"
    assert after["status"] == "active"
    assert after["created_at"] == before["created_at"]
    assert after["token_prefix"] == before["token_prefix"]
    assert datetime.fromisoformat(after["updated_at"]) > datetime.fromisoformat(
        before["updated_at"]
    )
    assert await read(admin_client, created) == after


async def test_disable_and_re_enable(admin_client: AsyncClient) -> None:
    created = await create(admin_client)

    disabled = await patch(admin_client, created, {"status": "disabled"})
    enabled = await patch(admin_client, created, {"status": "active"})

    assert disabled.status_code == 200
    assert disabled.json()["status"] == "disabled"
    assert disabled.json()["revoked_at"] is None
    assert enabled.status_code == 200
    assert enabled.json()["status"] == "active"


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"name": "Stripe", "status": "active", "signature_header": "X-Signature"},
        {"signature_secret": None},
        {"event_id_header": None},
    ],
)
async def test_patch_without_changes_is_a_no_op(
    admin_client: AsyncClient, body: dict[str, Any]
) -> None:
    created = await create(admin_client)
    before = await read(admin_client, created)

    response = await patch(admin_client, created, body)

    assert response.status_code == 200
    assert response.json() == before


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({"status": "revoked"}, "status"),
        ({"status": "paused"}, "status"),
        ({"status": None}, "status"),
        ({"name": None}, "name"),
        ({"name": ""}, "name"),
        ({"name": "n" * 121}, "name"),
        ({"token_prefix": "abcdefgh"}, "token_prefix"),
        ({"signature_header": None}, "signature_header"),
        ({"signature_header": "Bad Name"}, "signature_header"),
        ({"signature_secret": ""}, "signature_secret"),
        ({"name": "Renamed", "signature_secret": "bad\x00secret"}, "signature_secret"),
        ({"has_signature_secret": False}, "has_signature_secret"),
        ({"event_id_header": ""}, "event_id_header"),
        ({"event_id_header": "Bad Name"}, "event_id_header"),
        ({"name": "Renamed", "event_id_header": "X-Auth-Token"}, "event_id_header"),
    ],
)
async def test_invalid_patch_changes_nothing(
    admin_client: AsyncClient, app: FastAPI, body: dict[str, Any], field: str
) -> None:
    created = await create(admin_client, signature_secret=SECRET)
    before = await read(admin_client, created)

    assert_problem(await patch(admin_client, created, body), 422, field)

    assert await read(admin_client, created) == before
    assert decrypt_secret(await stored_secret(app, created)) == SECRET


def updated_at(endpoint: dict[str, Any]) -> datetime:
    return datetime.fromisoformat(endpoint["updated_at"])


async def test_set_and_replace_the_signature_secret(
    admin_client: AsyncClient, app: FastAPI
) -> None:
    created = await create(admin_client)
    before = await read(admin_client, created)

    first = (await patch(admin_client, created, {"signature_secret": "whsec-old-111"})).json()
    second = (await patch(admin_client, created, {"signature_secret": "whsec-new-222"})).json()

    assert first["has_signature_secret"] is True
    assert first["signature_header"] == "X-Signature"
    assert second["has_signature_secret"] is True
    assert updated_at(before) < updated_at(first) < updated_at(second)
    assert decrypt_secret(await stored_secret(app, created)) == "whsec-new-222"


async def test_remove_the_signature_secret(admin_client: AsyncClient, app: FastAPI) -> None:
    created = await create(
        admin_client, signature_secret=SECRET, signature_header="X-Hub-Signature-256"
    )

    response = await patch(admin_client, created, {"signature_secret": None})

    assert response.status_code == 200
    after = response.json()
    assert after["has_signature_secret"] is False
    assert after["signature_header"] == "X-Hub-Signature-256"
    assert updated_at(after) > updated_at(created)
    assert await stored_secret(app, created) is None


async def test_change_the_signature_header_only(admin_client: AsyncClient, app: FastAPI) -> None:
    created = await create(admin_client, signature_secret=SECRET)
    ciphertext = await stored_secret(app, created)

    response = await patch(admin_client, created, {"signature_header": "X-Hub-Signature-256"})

    assert response.json()["signature_header"] == "X-Hub-Signature-256"
    assert response.json()["has_signature_secret"] is True
    assert updated_at(response.json()) > updated_at(created)
    assert await stored_secret(app, created) == ciphertext


async def test_rename_keeps_the_signature_settings(admin_client: AsyncClient, app: FastAPI) -> None:
    created = await create(
        admin_client, signature_secret=SECRET, signature_header="X-Hub-Signature-256"
    )

    response = await patch(admin_client, created, {"name": "Renamed"})

    assert response.json()["has_signature_secret"] is True
    assert response.json()["signature_header"] == "X-Hub-Signature-256"
    assert decrypt_secret(await stored_secret(app, created)) == SECRET


@pytest.mark.parametrize("body", [{"signature_secret": None}, {"signature_header": "X-Other"}])
async def test_revoked_endpoint_signature_settings_are_frozen(
    admin_client: AsyncClient, body: dict[str, Any]
) -> None:
    created = await create(admin_client, signature_secret=SECRET)
    revoked = (await revoke(admin_client, created)).json()

    assert_problem(await patch(admin_client, created, body), 409)

    assert await read(admin_client, created) == revoked
    assert revoked["has_signature_secret"] is True


async def test_set_change_and_clear_the_event_id_header(admin_client: AsyncClient) -> None:
    created = await create(
        admin_client, signature_secret=SECRET, signature_header="X-Hub-Signature-256"
    )

    first = (await patch(admin_client, created, {"event_id_header": "X-Event-Id"})).json()
    second = (await patch(admin_client, created, {"event_id_header": "Webhook-Id"})).json()
    third = (await patch(admin_client, created, {"event_id_header": None})).json()

    assert [e["event_id_header"] for e in (first, second, third)] == [
        "X-Event-Id",
        "Webhook-Id",
        None,
    ]
    assert updated_at(created) < updated_at(first) < updated_at(second) < updated_at(third)
    for endpoint in (first, second, third):
        assert endpoint["has_signature_secret"] is True
        assert endpoint["signature_header"] == "X-Hub-Signature-256"


async def test_other_changes_keep_the_event_id_header(admin_client: AsyncClient) -> None:
    created = await create(admin_client, event_id_header="X-Event-Id")

    renamed = await patch(admin_client, created, {"name": "Renamed"})
    secret = await patch(admin_client, created, {"signature_secret": SECRET})

    assert renamed.json()["event_id_header"] == "X-Event-Id"
    assert secret.json()["event_id_header"] == "X-Event-Id"


async def test_same_event_id_header_is_a_no_op(admin_client: AsyncClient) -> None:
    created = await create(admin_client, event_id_header="X-Event-Id")
    before = await read(admin_client, created)

    response = await patch(admin_client, created, {"event_id_header": "X-Event-Id"})

    assert response.status_code == 200
    assert response.json() == before


@pytest.mark.parametrize(
    ("stored", "body", "field"),
    [
        (
            {"signature_header": "X-Hub-Signature-256"},
            {"event_id_header": "x-hub-signature-256"},
            "event_id_header",
        ),
        (
            {"event_id_header": "Webhook-Id"},
            {"signature_header": "webhook-id"},
            "signature_header",
        ),
        ({}, {"event_id_header": "X-Same", "signature_header": "x-same"}, "event_id_header"),
    ],
    ids=["to-stored-signature-header", "to-stored-event-id-header", "both-sent"],
)
async def test_patch_cannot_make_the_two_headers_equal(
    admin_client: AsyncClient,
    stored: dict[str, Any],
    body: dict[str, Any],
    field: str,
) -> None:
    created = await create(admin_client, **stored)
    before = await read(admin_client, created)

    response = await patch(admin_client, created, body)

    assert_problem(response, 422, field)
    assert await read(admin_client, created) == before


async def test_both_headers_can_be_swapped_in_one_request(admin_client: AsyncClient) -> None:
    created = await create(
        admin_client, event_id_header="Webhook-Id", signature_header="Webhook-Signature"
    )

    response = await patch(
        admin_client,
        created,
        {"event_id_header": "X-Event-Id", "signature_header": "Webhook-Id"},
    )

    assert response.status_code == 200, response.text
    assert response.json()["event_id_header"] == "X-Event-Id"
    assert response.json()["signature_header"] == "Webhook-Id"


@pytest.mark.parametrize("header", [None, "Webhook-Id"])
async def test_revoked_endpoint_event_id_header_is_frozen(
    admin_client: AsyncClient, header: str | None
) -> None:
    created = await create(admin_client, event_id_header="X-Event-Id")
    revoked = (await revoke(admin_client, created)).json()

    assert_problem(await patch(admin_client, created, {"event_id_header": header}), 409)

    assert await read(admin_client, created) == revoked
    assert revoked["event_id_header"] == "X-Event-Id"


async def test_patch_unknown_endpoint(admin_client: AsyncClient) -> None:
    assert_problem(await admin_client.patch(UNKNOWN, json={"name": "X"}), 404)


async def test_patch_malformed_id(admin_client: AsyncClient) -> None:
    response = await admin_client.patch(f"{API}/endpoints/not-a-uuid", json={"name": "X"})

    assert_problem(response, 422, "endpoint_id")


# Revoke


@pytest.mark.parametrize("status", ["active", "disabled"])
async def test_revoke(admin_client: AsyncClient, status: str) -> None:
    created = await create(admin_client)
    await patch(admin_client, created, {"status": status})

    response = await revoke(admin_client, created)

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "revoked"
    assert body["revoked_at"] is not None
    assert body["updated_at"] == body["revoked_at"]


async def test_revoke_is_idempotent(admin_client: AsyncClient) -> None:
    created = await create(admin_client)
    first = await revoke(admin_client, created)

    second = await revoke(admin_client, created)

    assert second.status_code == 200
    assert second.json() == first.json()


@pytest.mark.parametrize("body", [{"status": "active"}, {"name": "New"}, {}])
async def test_revoked_endpoint_cannot_be_patched(
    admin_client: AsyncClient, body: dict[str, Any]
) -> None:
    created = await create(admin_client)
    revoked = (await revoke(admin_client, created)).json()

    assert_problem(await patch(admin_client, created, body), 409)

    assert await read(admin_client, created) == revoked


async def test_revoke_unknown_endpoint(admin_client: AsyncClient) -> None:
    assert_problem(await admin_client.post(f"{UNKNOWN}/revoke"), 404)


async def test_revoke_malformed_id(admin_client: AsyncClient) -> None:
    response = await admin_client.post(f"{API}/endpoints/not-a-uuid/revoke")

    assert_problem(response, 422, "endpoint_id")


# Concurrency


async def test_concurrent_re_enable_and_revoke(admin_client: AsyncClient) -> None:
    project_id = await create_project(admin_client)
    for _ in range(10):
        created = await create(admin_client, project_id)
        await patch(admin_client, created, {"status": "disabled"})

        enabled, revoked = await asyncio.gather(
            patch(admin_client, created, {"status": "active"}),
            revoke(admin_client, created),
        )

        # The PATCH wins the race (200) or sees the revocation (409); revoke always succeeds.
        assert enabled.status_code in (200, 409)
        assert revoked.status_code == 200
        assert (await read(admin_client, created))["status"] == "revoked"


async def test_patch_waits_for_an_uncommitted_revoke(
    admin_client: AsyncClient, app: FastAPI
) -> None:
    """Forces the dangerous interleaving, which `gather` only hits by chance."""
    created = await create(admin_client)
    await patch(admin_client, created, {"status": "disabled"})

    async with app.state.sessionmaker() as session:
        endpoint = await session.get(IngestEndpoint, UUID(created["id"]), with_for_update=True)
        endpoint.status = EndpointStatus.REVOKED
        endpoint.revoked_at = func.now()
        await session.flush()

        request = asyncio.create_task(patch(admin_client, created, {"status": "active"}))
        done, _ = await asyncio.wait({request}, timeout=0.5)
        assert not done, "PATCH did not wait for the row lock"
        await session.commit()

    assert_problem(await request, 409)
    assert (await read(admin_client, created))["status"] == "revoked"


# Auth


async def test_unauthenticated_create_stores_nothing(
    client: AsyncClient, auth_headers: dict[str, str]
) -> None:
    response = await client.post(f"{API}/projects", json={"name": "P"}, headers=auth_headers)
    url = collection(response.json()["id"])

    denied = await client.post(
        url, json={"name": "Stripe"}, headers={"Authorization": "Bearer wrong-key"}
    )

    assert_problem(denied, 401)
    assert (await client.get(url, headers=auth_headers)).json()["items"] == []


async def test_unauthenticated_revoke_changes_nothing(
    client: AsyncClient, auth_headers: dict[str, str]
) -> None:
    project = await client.post(f"{API}/projects", json={"name": "P"}, headers=auth_headers)
    created = (
        await client.post(
            collection(project.json()["id"]), json={"name": "Stripe"}, headers=auth_headers
        )
    ).json()

    assert_problem(await client.post(f"{item(created)}/revoke"), 401)

    body = (await client.get(item(created), headers=auth_headers)).json()
    assert body["status"] == "active"
