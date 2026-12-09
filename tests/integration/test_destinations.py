import logging
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import select, text

from app.crypto import decrypt_secret
from app.destinations.models import Destination
from tests.integration.destination_helpers import (
    API,
    SECRET,
    UNKNOWN_ID,
    URL,
    assert_problem,
    auth,
    collection,
    create,
    create_project,
    item,
    listed,
    read,
    walk,
)

pytestmark = pytest.mark.usefixtures("fake_dns")

KEYS = {
    "id",
    "project_id",
    "name",
    "url",
    "status",
    "timeout_ms",
    "max_attempts",
    "auth_header_name",
    "has_auth_header",
    "created_at",
    "updated_at",
}
UNKNOWN = f"{API}/destinations/{UNKNOWN_ID}"


@pytest.fixture
def private_allowed(app: FastAPI) -> None:
    app.state.settings = app.state.settings.model_copy(update={"allow_private_destinations": True})


async def stored(app: FastAPI) -> Sequence[Destination]:
    async with app.state.sessionmaker() as session:
        return (await session.scalars(select(Destination).order_by(Destination.created_at))).all()


async def post(client: AsyncClient, **body: Any) -> Response:
    project_id = await create_project(client)
    return await client.post(collection(project_id), json={"name": "Orders", "url": URL} | body)


# Representation and create


async def test_response_shape(admin_client: AsyncClient) -> None:
    body = await read(admin_client, await create(admin_client))

    assert set(body) == KEYS
    for field in ("created_at", "updated_at"):
        assert datetime.fromisoformat(body[field]).utcoffset() == timedelta(0)
    assert body["auth_header_name"] is None
    assert body["has_auth_header"] is False


async def test_create_with_defaults(admin_client: AsyncClient) -> None:
    project_id = await create_project(admin_client)

    body = await create(admin_client, project_id, name="Orders service")

    assert body["project_id"] == project_id
    assert body["name"] == "Orders service"
    assert body["url"] == URL
    assert body["status"] == "active"
    assert body["timeout_ms"] == 10_000
    assert body["max_attempts"] == 5
    assert body["auth_header_name"] is None
    assert body["has_auth_header"] is False
    assert body["created_at"] == body["updated_at"]
    assert await read(admin_client, body) == body


async def test_create_with_all_options(admin_client: AsyncClient) -> None:
    url = "https://hooks.example.com:8443/billing?source=wo"

    body = await create(admin_client, url=url, timeout_ms=5000, max_attempts=3, auth_header=auth())

    assert body["url"] == url
    assert body["timeout_ms"] == 5000
    assert body["max_attempts"] == 3
    assert body["auth_header_name"] == "Authorization"
    assert body["has_auth_header"] is True


async def test_create_in_unknown_project(admin_client: AsyncClient, app: FastAPI) -> None:
    response = await admin_client.post(collection(UNKNOWN_ID), json={"name": "x", "url": URL})

    assert_problem(response, 404)
    assert not await stored(app)


async def test_create_with_malformed_project_id(admin_client: AsyncClient) -> None:
    response = await admin_client.post(collection("not-a-uuid"), json={"name": "x", "url": URL})

    assert_problem(response, 422, "project_id")


@pytest.mark.parametrize("name", [..., "", None, "n" * 121])
async def test_invalid_name(admin_client: AsyncClient, name: Any) -> None:
    project_id = await create_project(admin_client)
    body = {"url": URL} if name is ... else {"url": URL, "name": name}

    assert_problem(await admin_client.post(collection(project_id), json=body), 422, "name")


@pytest.mark.parametrize(
    ("field", "value"),
    [("timeout_ms", 999), ("timeout_ms", 30_001), ("max_attempts", 0), ("max_attempts", 11)],
)
async def test_out_of_range_numbers(
    admin_client: AsyncClient, app: FastAPI, field: str, value: int
) -> None:
    assert_problem(await post(admin_client, **{field: value}), 422, field)
    assert not await stored(app)


@pytest.mark.parametrize(("timeout_ms", "max_attempts"), [(1000, 1), (30_000, 10)])
async def test_boundary_numbers(
    admin_client: AsyncClient, timeout_ms: int, max_attempts: int
) -> None:
    body = await create(admin_client, timeout_ms=timeout_ms, max_attempts=max_attempts)

    assert (body["timeout_ms"], body["max_attempts"]) == (timeout_ms, max_attempts)


@pytest.mark.parametrize("extra", [{"status": "disabled"}, {"id": UNKNOWN_ID}])
async def test_client_cannot_choose_status_or_id(
    admin_client: AsyncClient, app: FastAPI, extra: dict[str, str]
) -> None:
    assert_problem(await post(admin_client, **extra), 422)
    assert not await stored(app)


# SSRF


@pytest.mark.parametrize(
    "url",
    [
        # Scheme
        "ftp://hooks.example.com/x",
        "file:///etc/passwd",
        "gopher://hooks.example.com",
        "hooks.example.com/x",
        # User info
        "https://user:pass@hooks.example.com/x",
        "https://user@hooks.example.com/x",
        # Fragment, host, characters, length
        "https://hooks.example.com/x#frag",
        "https:///x",
        "https://hooks.example.com/a b",
        "https://hooks.example.com/" + "a" * 2023,
        # Port
        "https://hooks.example.com:22/x",
        "http://hooks.example.com:6379/",
        # Non-public IP literals
        "http://127.0.0.1/",
        "http://10.0.0.5/",
        "http://192.168.1.10/",
        "http://172.16.0.1/",
        "http://100.64.0.1/",
        "http://169.254.169.254/latest/meta-data/",
        "http://0.0.0.0/",
        "http://224.0.0.1/",
        "http://[::1]/",
        "http://[fd00::1]/",
        "http://[::ffff:127.0.0.1]/",
        # Other notations of 127.0.0.1
        "http://2130706433/",
        "http://0x7f.0.0.1/",
        # Names
        "http://localhost:8080/",
        "https://internal.example.com/",
        "https://mixed.example.com/",
        "https://does-not-exist.example.com/",
    ],
)
async def test_unsafe_url_is_rejected(admin_client: AsyncClient, app: FastAPI, url: str) -> None:
    response = await post(admin_client, url=url)

    assert_problem(response, 422, "url")
    for address in ("10.1.2.3", "10.0.0.7"):
        assert address not in response.text
    assert not await stored(app)


@pytest.mark.parametrize(
    "url",
    [
        "http://hooks.example.com/x",
        "https://hooks.example.com/x",
        "https://hooks.example.com:8443/x",
    ],
)
async def test_public_url_is_accepted(admin_client: AsyncClient, url: str) -> None:
    assert (await create(admin_client, url=url))["url"] == url


@pytest.mark.usefixtures("private_allowed")
async def test_development_flag_allows_private_hosts_only(admin_client: AsyncClient) -> None:
    for url in ("http://httpbin:8080/status/200", "http://127.0.0.1:8080/"):
        await create(admin_client, url=url)

    for url in ("ftp://httpbin/", "http://user:pw@httpbin:8080/", "http://httpbin:6379/"):
        assert_problem(await post(admin_client, url=url), 422, "url")


# Auth header


async def test_auth_value_is_never_returned(admin_client: AsyncClient) -> None:
    project_id = await create_project(admin_client)
    created = await admin_client.post(
        collection(project_id), json={"name": "x", "url": URL, "auth_header": auth()}
    )
    destination = created.json()

    responses = [
        created,
        await admin_client.get(item(destination)),
        await admin_client.get(collection(project_id)),
        await admin_client.patch(item(destination), json={"name": "Renamed"}),
    ]

    for response in responses:
        assert response.is_success, response.text
        assert "s3cr3t-value" not in response.text
        for body in response.json().get("items", [response.json()]):
            assert set(body) == KEYS
            assert body["auth_header_name"] == "Authorization"
            assert body["has_auth_header"] is True


async def test_auth_value_is_stored_encrypted(admin_client: AsyncClient, app: FastAPI) -> None:
    await create(admin_client, auth_header=auth())
    await create(admin_client, auth_header=auth())

    async with app.state.engine.connect() as connection:
        rows = (await connection.execute(text("SELECT d::text FROM destinations d"))).scalars()
        dumped = " ".join(rows)
    first, second = await stored(app)

    assert "s3cr3t-value" not in dumped
    # `bytea` is dumped as hex.
    assert b"s3cr3t-value".hex() not in dumped
    assert decrypt_secret(first.auth_header_value_encrypted) == SECRET
    assert first.auth_header_value_encrypted != second.auth_header_value_encrypted


async def test_auth_value_is_not_logged(
    admin_client: AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    # The app caps this logger. Here it is the test client's, and proves capture works.
    caplog.set_level(logging.DEBUG, logger="httpx")

    destination = await create(admin_client, auth_header=auth())
    response = await admin_client.patch(
        item(destination), json={"auth_header": auth("Bearer n3w-s3cr3t")}
    )

    assert response.status_code == 200
    logged = "\n".join(f"{record.getMessage()} {record.__dict__}" for record in caplog.records)
    assert caplog.records
    assert "s3cr3t-value" not in logged
    assert "n3w-s3cr3t" not in logged


@pytest.mark.parametrize(
    "header",
    [
        {"name": "Authorization"},
        {"name": "", "value": "zz-secret"},
        {"name": "Bad Name", "value": "zz-secret"},
        {"name": "X-Token\n", "value": "zz-secret"},
        {"name": "Host", "value": "zz-secret"},
        {"name": "x-webhook-observatory-attempt", "value": "zz-secret"},
        {"name": "X-Token", "value": ""},
        {"name": "X-Token", "value": "zz-secret\r\nInjected: yes"},
        {"name": "X-Token", "value": "zz-secret\x00"},
        {"name": "X-Token", "value": "zz-secret" + "a" * 4096},
        {"name": "X-Token", "value": "zz-secret", "extra": 1},
        "Bearer zz-secret",
    ],
)
async def test_invalid_auth_header(admin_client: AsyncClient, app: FastAPI, header: Any) -> None:
    response = await post(admin_client, auth_header=header)

    assert_problem(response, 422, "auth_header")
    assert "zz-secret" not in response.text
    assert not await stored(app)


# Get and list


async def test_disabled_destination_is_readable(admin_client: AsyncClient) -> None:
    destination = await create(admin_client)
    await admin_client.patch(item(destination), json={"status": "disabled"})

    assert (await read(admin_client, destination))["status"] == "disabled"


async def test_get_unknown_and_malformed(admin_client: AsyncClient) -> None:
    assert_problem(await admin_client.get(UNKNOWN), 404)
    assert_problem(await admin_client.get(f"{API}/destinations/not-a-uuid"), 422, "destination_id")


async def test_list_is_newest_first_and_scoped(admin_client: AsyncClient) -> None:
    project_id = await create_project(admin_client)
    created = [await create(admin_client, project_id, name=name) for name in "ABC"]
    await create(admin_client, name="X")
    await admin_client.patch(item(created[0]), json={"status": "disabled"})

    response = await admin_client.get(collection(project_id))

    body = response.json()
    assert [(d["name"], d["status"]) for d in body["items"]] == [
        ("C", "active"),
        ("B", "active"),
        ("A", "disabled"),
    ]
    assert body["next_cursor"] is None


async def test_list_empty_project(admin_client: AsyncClient) -> None:
    response = await admin_client.get(collection(await create_project(admin_client)))

    assert response.status_code == 200
    assert response.json() == {"items": [], "next_cursor": None}


async def test_list_walks_pages(admin_client: AsyncClient) -> None:
    project_id = await create_project(admin_client)
    ids = [(await create(admin_client, project_id))["id"] for _ in range(5)]

    pages = await walk(admin_client, collection(project_id), limit=2)

    assert [len(page) for page in pages] == [2, 2, 1]
    assert [id_ for page in pages for id_ in page] == ids[::-1]


async def test_list_errors(admin_client: AsyncClient) -> None:
    project_id = await create_project(admin_client)

    assert_problem(await admin_client.get(f"{collection(project_id)}?limit=201"), 422, "limit")
    assert_problem(await admin_client.get(collection(UNKNOWN_ID)), 404)
    assert_problem(await admin_client.get(collection("not-a-uuid")), 422, "project_id")


# Patch


async def test_patch_url_and_timeout(admin_client: AsyncClient) -> None:
    before = await create(admin_client, url="https://hooks.example.com/a")

    response = await admin_client.patch(
        item(before), json={"url": "https://hooks.example.com/b", "timeout_ms": 2000}
    )

    assert response.status_code == 200
    after = response.json()
    assert after["url"] == "https://hooks.example.com/b"
    assert after["timeout_ms"] == 2000
    assert after["created_at"] == before["created_at"]
    assert datetime.fromisoformat(after["updated_at"]) > datetime.fromisoformat(
        before["updated_at"]
    )
    assert await read(admin_client, before) == after


async def test_patch_with_unsafe_url_changes_nothing(admin_client: AsyncClient) -> None:
    before = await create(admin_client)

    response = await admin_client.patch(
        item(before), json={"url": "http://169.254.169.254/", "name": "New"}
    )

    assert_problem(response, 422, "url")
    assert await read(admin_client, before) == before


async def test_patch_disable_and_enable(admin_client: AsyncClient) -> None:
    destination = await create(admin_client)

    for status in ("disabled", "active"):
        response = await admin_client.patch(item(destination), json={"status": status})
        assert response.status_code == 200
        assert response.json()["status"] == status


async def test_patch_replaces_the_auth_header(admin_client: AsyncClient, app: FastAPI) -> None:
    destination = await create(admin_client, auth_header=auth("Bearer old-s3cr3t"))

    response = await admin_client.patch(
        item(destination), json={"auth_header": auth("n3w-s3cr3t", "X-Api-Key")}
    )

    assert response.status_code == 200
    assert response.json()["auth_header_name"] == "X-Api-Key"
    assert response.json()["has_auth_header"] is True
    assert response.json()["updated_at"] != destination["updated_at"]
    (row,) = await stored(app)
    assert decrypt_secret(row.auth_header_value_encrypted) == "n3w-s3cr3t"


async def test_patch_removes_the_auth_header(admin_client: AsyncClient, app: FastAPI) -> None:
    destination = await create(admin_client, auth_header=auth())

    response = await admin_client.patch(item(destination), json={"auth_header": None})

    assert response.status_code == 200
    assert response.json()["auth_header_name"] is None
    assert response.json()["has_auth_header"] is False
    assert response.json()["updated_at"] != destination["updated_at"]
    (row,) = await stored(app)
    assert row.auth_header_value_encrypted is None


async def test_patch_of_other_members_keeps_the_auth_header(
    admin_client: AsyncClient, app: FastAPI
) -> None:
    destination = await create(admin_client, auth_header=auth())

    response = await admin_client.patch(item(destination), json={"name": "Renamed"})

    assert response.json()["has_auth_header"] is True
    (row,) = await stored(app)
    assert decrypt_secret(row.auth_header_value_encrypted) == SECRET


async def test_patch_without_changes(admin_client: AsyncClient) -> None:
    before = await create(admin_client)

    for body in (
        {},
        {"name": "Orders", "status": "active", "timeout_ms": 10_000},
        {"auth_header": None},
    ):
        response = await admin_client.patch(item(before), json=body)
        assert response.status_code == 200
        assert response.json() == before


@pytest.mark.parametrize(
    "body",
    [
        {"name": None},
        {"url": None},
        {"status": None},
        {"status": "paused"},
        {"timeout_ms": None},
        {"max_attempts": None},
        {"max_attempts": 0},
        {"project_id": UNKNOWN_ID},
        {"auth_header": {"name": "Host", "value": "x"}},
    ],
)
async def test_patch_with_invalid_values(admin_client: AsyncClient, body: dict[str, Any]) -> None:
    before = await create(admin_client)

    assert_problem(await admin_client.patch(item(before), json=body), 422)
    assert await read(admin_client, before) == before


async def test_patch_unknown_and_malformed(admin_client: AsyncClient) -> None:
    assert_problem(await admin_client.patch(UNKNOWN, json={"name": "X"}), 404)
    assert_problem(
        await admin_client.patch(f"{API}/destinations/not-a-uuid", json={"name": "X"}), 422
    )


# Authentication


async def test_unauthenticated_create_has_no_effect(
    admin_client: AsyncClient, client: AsyncClient, fake_dns: list[str]
) -> None:
    project_id = await create_project(admin_client)

    response = await client.post(
        collection(project_id),
        json={"name": "x", "url": URL},
        headers={"Authorization": "Bearer wrong"},
    )

    assert response.status_code == 401
    assert fake_dns == []
    assert await listed(admin_client, collection(project_id)) == []


async def test_unauthenticated_patch_has_no_effect(
    admin_client: AsyncClient, client: AsyncClient
) -> None:
    destination = await create(admin_client)

    response = await client.patch(item(destination), json={"status": "disabled"})

    assert response.status_code == 401
    assert (await read(admin_client, destination))["status"] == "active"
