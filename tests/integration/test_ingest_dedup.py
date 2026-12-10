"""Deduplication at ingest. Scenarios of the `event-deduplication` capability."""

import asyncio
import logging
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.events.models import Event
from app.worker.retention import delete_batch
from tests.integration.delivery_helpers import deliveries_of, setup_route
from tests.integration.destination_helpers import create_project, listed
from tests.integration.test_ingest import (
    accepted,
    assert_problem,
    count_events,
    server_url,  # noqa: F401  (fixture)
    set_status,
    small_limit,  # noqa: F401  (fixture)
    stored_body,
    url,
)
from tests.integration.test_ingest_signatures import (
    SECRET,
    WRONG,
    count_deliveries,
    create_endpoint,
    linked_destination,
    patch,
    sign,
)

API = "/api/v1"
HEADER = "X-Event-Id"


async def dedup_endpoint(
    admin: AsyncClient, project_id: str | None = None, **body: Any
) -> dict[str, Any]:
    return await create_endpoint(admin, project_id, **({"event_id_header": HEADER} | body))


async def send(
    client: AsyncClient,
    endpoint: dict[str, Any],
    event_id: str | None = "evt_123",
    body: bytes = b"{}",
    headers: dict[str, str] | None = None,
) -> Response:
    sent = {} if event_id is None else {HEADER: event_id}
    return await client.post(url(endpoint), content=body, headers=sent | (headers or {}))


def assert_duplicate(response: Response, of: Response) -> None:
    """`of` is the `202` that stored the event."""
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/json"
    assert response.json() == {
        "event_id": of.json()["event_id"],
        "status": "duplicate",
        "received_at": of.json()["received_at"],
    }


async def external_id(admin: AsyncClient, response: Response) -> str | None:
    return (await accepted(response, admin))["external_event_id"]


async def event_of(admin: AsyncClient, event_id: str) -> dict[str, Any]:
    return (await admin.get(f"{API}/events/{event_id}")).json()


# Reading the id


async def test_id_is_stored_with_the_event(client: AsyncClient, admin_client: AsyncClient) -> None:
    endpoint = await dedup_endpoint(admin_client)

    event = await accepted(await send(client, endpoint), admin_client)

    assert event["external_event_id"] == "evt_123"
    assert event["headers"]["x-event-id"] == "evt_123"


async def test_header_name_is_case_insensitive(
    client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint = await dedup_endpoint(admin_client, event_id_header="Webhook-Id")

    response = await client.post(url(endpoint), headers={"webhook-id": "msg_1"})

    assert await external_id(admin_client, response) == "msg_1"


async def test_surrounding_whitespace_is_not_part_of_the_id(
    client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint = await dedup_endpoint(admin_client)
    first = await send(client, endpoint)

    # In-process transport: a real HTTP client refuses to send such a value.
    padded = await send(client, endpoint, " evt_123 ")

    assert_duplicate(padded, of=first)


async def test_ids_are_case_sensitive(client: AsyncClient, admin_client: AsyncClient) -> None:
    endpoint = await dedup_endpoint(admin_client)
    await send(client, endpoint, "evt_abc")

    response = await send(client, endpoint, "EVT_ABC")

    assert await external_id(admin_client, response) == "EVT_ABC"


@pytest.mark.parametrize(
    "event_id", [None, "", "   ", "x" * 256], ids=["absent", "empty", "blank", "too-long"]
)
async def test_request_without_a_usable_id_is_always_stored(
    client: AsyncClient, admin_client: AsyncClient, event_id: str | None
) -> None:
    endpoint = await dedup_endpoint(admin_client)

    first = await send(client, endpoint, event_id)
    second = await send(client, endpoint, event_id)

    assert await external_id(admin_client, first) is None
    assert await external_id(admin_client, second) is None
    assert first.json()["event_id"] != second.json()["event_id"]


async def test_repeated_header_is_stored_without_an_id(
    client: AsyncClient, admin_client: AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    endpoint = await dedup_endpoint(admin_client)
    await send(client, endpoint, "evt_1")
    caplog.set_level(logging.INFO)

    response = await client.post(url(endpoint), headers=[(HEADER, "evt_1"), (HEADER, "evt_2")])

    event = await accepted(response, admin_client)
    assert event["external_event_id"] is None
    assert event["headers"]["x-event-id"] == "evt_1, evt_2"
    [record] = [r for r in caplog.records if r.getMessage() == "ingest.event_id_unusable"]
    assert (str(record.endpoint_id), record.reason) == (endpoint["id"], "repeated")


async def test_id_of_maximum_length(client: AsyncClient, admin_client: AsyncClient) -> None:
    endpoint = await dedup_endpoint(admin_client)

    first = await send(client, endpoint, "x" * 255)
    second = await send(client, endpoint, "x" * 255)

    assert await external_id(admin_client, first) == "x" * 255
    assert_duplicate(second, of=first)


async def test_id_in_another_header_is_ignored(
    client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint = await dedup_endpoint(admin_client, event_id_header="Webhook-Id")

    first = await send(client, endpoint, "evt_1")
    second = await send(client, endpoint, "evt_1")

    assert await external_id(admin_client, first) is None
    assert await external_id(admin_client, second) is None


# Duplicates


async def test_second_request_with_the_same_id(
    client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint = await dedup_endpoint(admin_client)

    first = await send(client, endpoint)
    second = await send(client, endpoint)

    assert first.status_code == 202, first.text
    assert_duplicate(second, of=first)
    assert len(await listed(admin_client, f"{API}/events?endpoint_id={endpoint['id']}")) == 1


async def test_duplicate_creates_no_delivery(
    client: AsyncClient, admin_client: AsyncClient, app: FastAPI, fake_dns: list[str]
) -> None:
    project_id = await create_project(admin_client)
    endpoint = await dedup_endpoint(admin_client, project_id)
    destination = await linked_destination(admin_client, project_id, endpoint)
    first = await send(client, endpoint)

    for _ in range(2):
        assert_duplicate(await send(client, endpoint), of=first)

    deliveries = await listed(admin_client, f"{API}/deliveries?event_id={first.json()['event_id']}")
    assert [d["destination_id"] for d in deliveries] == [destination["id"]]
    assert await count_deliveries(app) == 1


async def test_first_event_wins_when_the_body_differs(
    client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint = await dedup_endpoint(admin_client)
    first = await send(client, endpoint, body=b'{"amount":10}')
    event = await accepted(first, admin_client)

    second = await send(client, endpoint, body=b"changed", headers={"Content-Type": "text/plain"})

    assert_duplicate(second, of=first)
    assert await event_of(admin_client, event["id"]) == event
    assert await stored_body(admin_client, event) == b'{"amount":10}'


async def test_different_ids_are_different_events(
    client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint = await dedup_endpoint(admin_client)

    first = await send(client, endpoint, "evt_1")
    second = await send(client, endpoint, "evt_2")

    assert (first.status_code, second.status_code) == (202, 202)
    assert first.json()["event_id"] != second.json()["event_id"]


async def test_duplicate_of_a_dead_lettered_event(
    client: AsyncClient, admin_client: AsyncClient, app: FastAPI, fake_dns: list[str]
) -> None:
    project_id = await create_project(admin_client)
    endpoint = await dedup_endpoint(admin_client, project_id)
    await linked_destination(admin_client, project_id, endpoint)
    first = await send(client, endpoint)
    async with app.state.engine.begin() as connection:
        await connection.execute(
            text(
                "UPDATE deliveries SET status = 'dead_letter', completed_at = now(), "
                "dead_letter_reason = 'max_attempts'"
            )
        )

    assert_duplicate(await send(client, endpoint), of=first)

    deliveries = await listed(admin_client, f"{API}/deliveries")
    assert [d["status"] for d in deliveries] == ["dead_letter"]


async def test_retry_after_a_failed_request_is_stored(
    client: AsyncClient, admin_client: AsyncClient, app: FastAPI, fake_dns: list[str]
) -> None:
    project_id = await create_project(admin_client)
    endpoint = await dedup_endpoint(admin_client, project_id)
    await linked_destination(admin_client, project_id, endpoint)
    # Makes the delivery INSERT fail while the event INSERT, which comes first, succeeds.
    async with app.state.engine.begin() as connection:
        await connection.execute(
            text(
                "ALTER TABLE deliveries ADD CONSTRAINT ck_test_always_fails CHECK (false) NOT VALID"
            )
        )
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as unguarded:
            failed = await send(unguarded, endpoint)
    finally:
        async with app.state.engine.begin() as connection:
            await connection.execute(
                text("ALTER TABLE deliveries DROP CONSTRAINT ck_test_always_fails")
            )
    assert failed.status_code >= 500
    assert await count_events(app) == 0

    retried = await send(client, endpoint)

    assert await external_id(admin_client, retried) == "evt_123"


# Scope


async def test_ids_are_unique_per_endpoint(client: AsyncClient, admin_client: AsyncClient) -> None:
    project_id = await create_project(admin_client)
    one = await dedup_endpoint(admin_client, project_id)
    two = await dedup_endpoint(admin_client, project_id)

    first = await send(client, one)
    second = await send(client, two)
    again = await send(client, two)

    for response, endpoint in ((first, one), (second, two)):
        event = await accepted(response, admin_client)
        assert (event["endpoint_id"], event["external_event_id"]) == (endpoint["id"], "evt_123")
    assert_duplicate(again, of=second)


# Concurrency


async def test_simultaneous_requests_store_one_event(
    client: AsyncClient, admin_client: AsyncClient, app: FastAPI, fake_dns: list[str]
) -> None:
    project_id = await create_project(admin_client)
    endpoint = await dedup_endpoint(admin_client, project_id)
    await linked_destination(admin_client, project_id, endpoint)

    responses = await asyncio.gather(*(send(client, endpoint) for _ in range(10)))

    assert sorted(r.status_code for r in responses) == [200] * 9 + [202]
    assert len({r.json()["event_id"] for r in responses}) == 1
    assert await count_events(app) == 1
    assert await count_deliveries(app) == 1


def uncommitted_event(endpoint: dict[str, Any]) -> Event:
    return Event(
        endpoint_id=UUID(endpoint["id"]),
        external_event_id="evt_123",
        method="POST",
        raw_body=b"",
        body_size=0,
        headers={},
        query_params={},
    )


@pytest.mark.parametrize("outcome", ["commit", "rollback"])
async def test_request_waits_for_an_uncommitted_event_with_its_id(
    client: AsyncClient, admin_client: AsyncClient, app: FastAPI, outcome: str
) -> None:
    """Forces the interleaving that `gather` only hits by chance."""
    endpoint = await dedup_endpoint(admin_client)

    async with app.state.sessionmaker() as session:
        event = uncommitted_event(endpoint)
        session.add(event)
        await session.flush()
        event_id = str(event.id)

        request = asyncio.create_task(send(client, endpoint))
        done, _ = await asyncio.wait({request}, timeout=0.5)
        assert not done, "ingest did not wait for the other transaction"
        await (session.commit() if outcome == "commit" else session.rollback())

    response = await request
    if outcome == "commit":
        assert response.status_code == 200, response.text
        assert response.json()["event_id"] == event_id
        assert response.json()["status"] == "duplicate"
    else:
        # The first writer stored nothing, so the waiting request stores the event.
        assert await external_id(admin_client, response) == "evt_123"
        assert response.json()["event_id"] != event_id
    assert await count_events(app) == 1


# Order of the checks


async def test_disabled_and_revoked_endpoints_say_nothing_about_ids(
    client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint = await dedup_endpoint(admin_client)
    await send(client, endpoint)
    responses = []

    for status in ("disabled", "revoked"):
        await set_status(admin_client, endpoint, status)
        for event_id in ("evt_123", "evt_999", None):
            responses.append(await send(client, endpoint, event_id))

    assert {r.status_code for r in responses} == {404}
    assert len({r.content for r in responses}) == 1


@pytest.mark.usefixtures("small_limit")
async def test_size_limit_comes_before_the_duplicate_check(
    client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint = await dedup_endpoint(admin_client)
    await send(client, endpoint)

    assert_problem(await send(client, endpoint, body=b"x" * 2048), 413)


async def test_signature_comes_before_the_duplicate_check(
    client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint = await dedup_endpoint(admin_client, signature_secret=SECRET)
    good = {"X-Signature": sign(SECRET, b"{}")}
    first = await send(client, endpoint, headers=good)
    assert first.status_code == 202, first.text

    for headers in ({}, {"X-Signature": WRONG}):
        known = await send(client, endpoint, "evt_123", headers=headers)
        unknown = await send(client, endpoint, "evt_999", headers=headers)
        assert_problem(known, 401)
        assert known.content == unknown.content

    assert_duplicate(await send(client, endpoint, headers=good), of=first)


async def test_other_method_with_a_known_id(client: AsyncClient, admin_client: AsyncClient) -> None:
    endpoint = await dedup_endpoint(admin_client)
    await send(client, endpoint)

    assert_problem(await client.get(url(endpoint), headers={HEADER: "evt_123"}), 405)


# Without the setting, and over time


async def test_endpoint_without_the_header_is_not_deduplicated(
    client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint = await create_endpoint(admin_client)

    first = await accepted(await send(client, endpoint), admin_client)
    second = await accepted(await send(client, endpoint), admin_client)

    assert first["id"] != second["id"]
    for event in (first, second):
        assert event["external_event_id"] is None
        assert event["headers"]["x-event-id"] == "evt_123"


async def test_duplicate_long_after_the_original(
    client: AsyncClient, admin_client: AsyncClient, app: FastAPI
) -> None:
    endpoint = await dedup_endpoint(admin_client)
    first = await send(client, endpoint)
    async with app.state.engine.begin() as connection:
        await connection.execute(
            text("UPDATE events SET received_at = received_at - interval '90 days'")
        )

    response = await send(client, endpoint)

    assert response.status_code == 200, response.text
    assert response.json()["event_id"] == first.json()["event_id"]


async def test_events_stored_before_the_setting_have_no_id(
    client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint = await create_endpoint(admin_client)
    before = await accepted(await send(client, endpoint), admin_client)

    await patch(admin_client, endpoint, event_id_header=HEADER)
    second = await send(client, endpoint)
    third = await send(client, endpoint)

    assert await external_id(admin_client, second) == "evt_123"
    assert second.json()["event_id"] != before["id"]
    assert_duplicate(third, of=second)
    assert await event_of(admin_client, before["id"]) == before


# Settings changes


async def test_clearing_the_header_turns_deduplication_off(
    client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint = await dedup_endpoint(admin_client)
    before = await accepted(await send(client, endpoint), admin_client)

    await patch(admin_client, endpoint, event_id_header=None)
    response = await send(client, endpoint)

    assert await external_id(admin_client, response) is None
    assert await event_of(admin_client, before["id"]) == before


async def test_changing_the_header_name(client: AsyncClient, admin_client: AsyncClient) -> None:
    endpoint = await dedup_endpoint(admin_client)
    await patch(admin_client, endpoint, event_id_header="Webhook-Id")

    old = [await send(client, endpoint, "evt_1") for _ in range(2)]
    new = [await client.post(url(endpoint), headers={"Webhook-Id": "msg_1"}) for _ in range(2)]

    for response in old:
        assert await external_id(admin_client, response) is None
    assert await external_id(admin_client, new[0]) == "msg_1"
    assert_duplicate(new[1], of=new[0])


async def test_stored_ids_count_after_the_header_is_set_again(
    client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint = await dedup_endpoint(admin_client)
    first = await send(client, endpoint, "evt_1")
    await patch(admin_client, endpoint, event_id_header=None)

    await patch(admin_client, endpoint, event_id_header="Webhook-Id")
    response = await client.post(url(endpoint), headers={"Webhook-Id": "evt_1"})

    assert_duplicate(response, of=first)


async def test_header_set_while_the_body_is_being_received(
    client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint = await create_endpoint(admin_client)

    async def body() -> AsyncIterator[bytes]:
        yield b"first half, "
        # The server asks for the body only after the token lookup.
        await patch(admin_client, endpoint, event_id_header=HEADER)
        yield b"second half"

    response = await client.post(url(endpoint), content=body(), headers={HEADER: "evt_1"})

    assert await external_id(admin_client, response) == "evt_1"


# Replay


async def test_replay_is_not_deduplicated(
    client: AsyncClient, admin_client: AsyncClient, app: FastAPI, fake_dns: list[str]
) -> None:
    project_id = await create_project(admin_client)
    endpoint = await dedup_endpoint(admin_client, project_id)
    destination = await linked_destination(admin_client, project_id, endpoint)
    first = await send(client, endpoint)
    event = await accepted(first, admin_client)
    replay = f"{API}/events/{event['id']}/replay"

    one = await admin_client.post(replay, json={"destination_id": destination["id"]})
    two = await admin_client.post(replay, json={"destination_id": destination["id"]})

    assert (one.status_code, two.status_code) == (201, 201), one.text
    assert one.json()["id"] != two.json()["id"]
    after = await event_of(admin_client, event["id"])
    # The two members a replay is meant to change: both describe the deliveries.
    ignored = {"deliveries": [], "delivery_summary": {}}
    assert after | ignored == event | ignored
    assert await count_events(app) == 1

    assert_duplicate(await send(client, endpoint), of=first)
    # The automatic delivery and the two replays.
    assert await count_deliveries(app) == 3


# Nothing sensitive leaves


async def test_duplicate_response_does_not_echo_the_request(
    client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint = await dedup_endpoint(admin_client)
    await send(client, endpoint, "evt_s3cr3t_123", b"first-body")

    response = await send(client, endpoint, "evt_s3cr3t_123", b"second-body")

    assert response.status_code == 200, response.text
    for value in (endpoint["token"], "evt_s3cr3t_123", "first-body", "second-body"):
        assert value not in response.text
        assert value not in str(response.headers)


async def test_duplicate_is_logged_without_request_data(
    server_url: str,  # noqa: F811
    admin_client: AsyncClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    endpoint = await dedup_endpoint(admin_client, signature_secret=SECRET)
    body = b"dup-body-xyz"
    signature = sign(SECRET, body)
    headers = {"X-Signature": signature}

    async with AsyncClient(base_url=server_url) as sender:
        first = await send(sender, endpoint, "evt_log_1", body, headers)
        caplog.set_level(logging.DEBUG)
        second = await send(sender, endpoint, "evt_log_1", body, headers)

    assert_duplicate(second, of=first)
    # httpx and httpcore are the test's sender, not the API process.
    records = [r for r in caplog.records if not r.name.startswith(("httpx", "httpcore"))]
    assert any(r.name == "uvicorn.access" for r in records)
    duplicates = [r for r in records if r.getMessage().startswith("ingest.duplicate")]
    assert [
        (r.levelno, r.getMessage(), str(r.endpoint_id), str(r.event_id)) for r in duplicates
    ] == [(logging.INFO, "ingest.duplicate", endpoint["id"], first.json()["event_id"])]
    logged = "\n".join(f"{r.getMessage()} {r.__dict__}" for r in records)
    for value in (endpoint["token"], signature, "dup-body-xyz"):
        assert value not in logged


# The database itself


async def test_database_refuses_a_second_event_with_the_same_id(
    admin_client: AsyncClient, app: FastAPI
) -> None:
    one = await dedup_endpoint(admin_client)
    two = await dedup_endpoint(admin_client)
    without_id = [uncommitted_event(one), uncommitted_event(one)]
    for event in without_id:
        event.external_event_id = None
    async with app.state.sessionmaker() as session:
        # Allowed: two without an id, and the same id on two endpoints.
        session.add_all([*without_id, uncommitted_event(one), uncommitted_event(two)])
        await session.commit()

    async with app.state.sessionmaker() as session:
        session.add(uncommitted_event(one))
        with pytest.raises(IntegrityError, match="uq_events_external_event_id_endpoint_id"):
            await session.commit()

    async with app.state.sessionmaker() as session:
        empty = uncommitted_event(one)
        empty.external_event_id = ""
        session.add(empty)
        with pytest.raises(IntegrityError, match="external_event_id_not_empty"):
            await session.commit()


@pytest.mark.usefixtures("fake_dns")
async def test_id_of_a_deleted_event_is_accepted_again(
    client: AsyncClient, admin_client: AsyncClient, app: FastAPI
) -> None:
    endpoint, _ = await setup_route(admin_client)
    await patch(admin_client, endpoint, event_id_header=HEADER)
    first = (await send(client, endpoint)).json()["event_id"]
    async with app.state.engine.begin() as connection:
        await connection.execute(text("UPDATE events SET received_at = now() - interval '8 days'"))
        await connection.execute(
            text("UPDATE deliveries SET status = 'succeeded', completed_at = now()")
        )
    async with app.state.sessionmaker() as session:
        assert await delete_batch(session, 7, 500) == (1, 1)

    response = await send(client, endpoint)

    assert response.status_code == 202, response.text
    second = response.json()["event_id"]
    assert second != first
    assert len(await deliveries_of(app, second)) == 1
