"""What the API writes: ingest outcomes, unhandled errors, the request id on records, and the
HTTP server's own records. Assertions are on the JSON lines, as an operator reads them."""

import asyncio
import json
import logging
import uuid
from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from app.config import Settings
from app.events import service
from app.logging_config import configure_logging
from tests.integration.server_helpers import served_app
from tests.integration.test_ingest import (
    accepted,
    create_endpoint,
    set_status,
    small_limit,  # noqa: F401  (fixture)
    url,
)
from tests.integration.test_ingest_dedup import dedup_endpoint, send
from tests.integration.test_ingest_signatures import SECRET, WRONG, signed_endpoint
from tests.integration.test_request_correlation import boom_router

Capture = Callable[..., Any]

OUTCOMES = {
    "ingest.accepted",
    "ingest.rejected",
    "ingest.duplicate",
    "ingest.signature_rejected",
    "ingest.signature_secret_unreadable",
}
BASE_FIELDS = {"timestamp", "level", "service", "logger", "message"}


def outcomes(lines: Any) -> list[dict[str, Any]]:
    return [record for record in lines() if record["message"] in OUTCOMES]


def members(record: dict[str, Any]) -> dict[str, Any]:
    """Everything but the base fields and the request id."""
    return {k: v for k, v in record.items() if k not in BASE_FIELDS | {"request_id"}}


@pytest.fixture
async def failing_client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    """Returns the `500` instead of re-raising what Starlette re-raises after answering."""
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as http:
        yield http


def break_storing(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fail(*args: object) -> None:
        raise RuntimeError("storing failed")

    monkeypatch.setattr(service, "_insert_unless_known", fail)


# One outcome record per ingest request


async def test_accepted(client: AsyncClient, admin_client: AsyncClient, log_lines: Capture) -> None:
    endpoint = await create_endpoint(admin_client)
    lines = log_lines()

    response = await client.post(url(endpoint), content=b"body-marker-555")

    event = await accepted(response, admin_client)
    [record] = outcomes(lines)
    assert (record["message"], record["level"]) == ("ingest.accepted", "INFO")
    assert record["logger"] == "app.events.ingest"
    assert members(record) == {"endpoint_id": endpoint["id"], "event_id": event["id"]}
    for value in (endpoint["token"], "body-marker-555"):
        assert value not in lines.text


async def test_unknown_disabled_and_revoked_are_logged_alike(
    client: AsyncClient, admin_client: AsyncClient, log_lines: Capture
) -> None:
    disabled = await create_endpoint(admin_client)
    revoked = await create_endpoint(admin_client)
    await set_status(admin_client, disabled, "disabled")
    await set_status(admin_client, revoked, "revoked")
    lines = log_lines(logging.DEBUG)

    for path in (url(disabled), url(revoked), "/ingest/unknown-token-xyz"):
        assert (await client.post(path, content=b"x")).status_code == 404

    records = outcomes(lines)
    assert [(r["message"], r["level"]) for r in records] == [("ingest.rejected", "INFO")] * 3
    assert [members(r) for r in records] == [{"reason": "not_found"}] * 3
    for value in (disabled["token"], revoked["token"], "unknown-token-xyz"):
        assert value not in lines.text


async def test_path_below_an_ingest_url(
    client: AsyncClient, admin_client: AsyncClient, log_lines: Capture
) -> None:
    endpoint = await create_endpoint(admin_client)
    lines = log_lines(logging.DEBUG)

    assert (await client.post(url(endpoint) + "/", content=b"x")).status_code == 404

    [record] = outcomes(lines)
    assert (record["message"], members(record)) == ("ingest.rejected", {"reason": "not_found"})
    assert endpoint["token"] not in lines.text


async def test_endpoint_revoked_while_the_body_is_received(
    client: AsyncClient, admin_client: AsyncClient, log_lines: Capture
) -> None:
    """The second `404` path: the lookup passed, storing found the endpoint inactive."""
    endpoint = await create_endpoint(admin_client)
    lines = log_lines()

    async def body() -> AsyncIterator[bytes]:
        yield b"first "
        await set_status(admin_client, endpoint, "revoked")
        yield b"second"

    assert (await client.post(url(endpoint), content=body())).status_code == 404

    [record] = outcomes(lines)
    assert (record["message"], members(record)) == ("ingest.rejected", {"reason": "not_found"})


@pytest.mark.usefixtures("small_limit")
async def test_oversized_body(
    client: AsyncClient, admin_client: AsyncClient, log_lines: Capture
) -> None:
    endpoint = await create_endpoint(admin_client)
    lines = log_lines()

    assert (await client.post(url(endpoint), content=b"x" * 2048)).status_code == 413

    [record] = outcomes(lines)
    assert record["message"] == "ingest.rejected"
    assert members(record) == {"endpoint_id": endpoint["id"], "reason": "too_large"}


async def test_wrong_signature(
    client: AsyncClient, admin_client: AsyncClient, log_lines: Capture
) -> None:
    endpoint = await signed_endpoint(admin_client)
    lines = log_lines(logging.DEBUG)

    response = await client.post(url(endpoint), headers={"X-Signature": f"sha256={WRONG}"})

    assert response.status_code == 401
    [record] = outcomes(lines)
    assert (record["message"], record["level"]) == ("ingest.signature_rejected", "INFO")
    assert members(record) == {"endpoint_id": endpoint["id"], "reason": "mismatch"}
    assert "deadbeef" not in lines.text
    assert SECRET not in lines.text


async def test_unreadable_signature_secret(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient, log_lines: Capture
) -> None:
    endpoint = await signed_endpoint(admin_client)
    # The same secret, encrypted under another key.
    other = Fernet(Fernet.generate_key()).encrypt(SECRET.encode())
    async with app.state.engine.begin() as connection:
        await connection.execute(
            text("UPDATE ingest_endpoints SET signature_secret_encrypted = :secret"),
            {"secret": other},
        )
    lines = log_lines()

    response = await client.post(url(endpoint), content=b"x")

    assert response.status_code == 500
    assert response.headers["content-type"] == "application/problem+json"
    [record] = outcomes(lines)
    assert (record["message"], record["level"]) == ("ingest.signature_secret_unreadable", "ERROR")
    assert members(record) == {"endpoint_id": endpoint["id"]}


async def test_duplicate(
    client: AsyncClient, admin_client: AsyncClient, log_lines: Capture
) -> None:
    endpoint = await dedup_endpoint(admin_client)
    first = await send(client, endpoint, "evt_secret_1")
    lines = log_lines(logging.DEBUG)

    assert (await send(client, endpoint, "evt_secret_1")).status_code == 200

    [record] = outcomes(lines)
    assert (record["message"], record["level"]) == ("ingest.duplicate", "INFO")
    assert members(record) == {
        "endpoint_id": endpoint["id"],
        "event_id": first.json()["event_id"],
    }
    assert "evt_secret_1" not in lines.text


async def test_unusable_event_id_is_logged_and_the_event_accepted(
    client: AsyncClient, admin_client: AsyncClient, log_lines: Capture
) -> None:
    endpoint = await dedup_endpoint(admin_client)
    lines = log_lines(logging.DEBUG)

    headers = [("X-Event-Id", "evt_value_1"), ("X-Event-Id", "evt_value_2")]
    assert (await client.post(url(endpoint), headers=headers)).status_code == 202

    [unusable] = lines("ingest.event_id_unusable")
    assert members(unusable) == {"endpoint_id": endpoint["id"], "reason": "repeated"}
    assert [r["message"] for r in outcomes(lines)] == ["ingest.accepted"]
    for value in ("evt_value_1", "evt_value_2"):
        assert value not in lines.text


async def test_nothing_is_accepted_when_storing_fails(
    admin_client: AsyncClient,
    failing_client: AsyncClient,
    log_lines: Capture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    endpoint = await create_endpoint(admin_client)
    break_storing(monkeypatch)
    lines = log_lines(logging.DEBUG)

    response = await failing_client.post(url(endpoint), content=b"x")

    assert response.status_code == 500
    assert response.headers["content-type"] == "application/problem+json"
    assert outcomes(lines) == []
    # Unhandled exception on the ingest route: the template, never the token.
    [record] = lines("request.unhandled_error")
    assert (record["method"], record["route"]) == ("POST", "/ingest/{token}")
    assert record["request_id"] == response.headers["x-request-id"]
    assert endpoint["token"] not in lines.text


async def test_method_not_allowed_writes_no_outcome(
    client: AsyncClient, admin_client: AsyncClient, log_lines: Capture
) -> None:
    endpoint = await create_endpoint(admin_client)
    lines = log_lines(logging.DEBUG)

    assert (await client.get(url(endpoint))).status_code == 405

    assert outcomes(lines) == []


# Unhandled errors


async def test_unhandled_error_is_one_record(
    app: FastAPI, failing_client: AsyncClient, log_lines: Capture
) -> None:
    app.include_router(boom_router)
    lines = log_lines()

    response = await failing_client.get("/test/boom/path-token", headers={"X-Request-ID": "req_42"})

    assert response.status_code == 500
    assert response.headers["x-request-id"] == "req_42"
    [record] = lines("request.unhandled_error")
    assert (record["level"], record["request_id"]) == ("ERROR", "req_42")
    assert (record["method"], record["route"]) == ("GET", "/test/boom/{item}")
    assert "RuntimeError" in record["exception"]
    # One line although the stack trace has many.
    assert "\n" in record["exception"]
    assert "path-token" not in json.dumps(record)


# The request id on records


async def test_supplied_request_id_is_on_the_record(
    client: AsyncClient, admin_client: AsyncClient, log_lines: Capture
) -> None:
    endpoint = await create_endpoint(admin_client)
    lines = log_lines()

    await client.post(url(endpoint), headers={"X-Request-ID": "req_42"})

    [record] = lines("ingest.accepted")
    assert record["request_id"] == "req_42"


async def test_generated_request_id_matches_the_response(
    client: AsyncClient, admin_client: AsyncClient, log_lines: Capture
) -> None:
    endpoint = await create_endpoint(admin_client)
    lines = log_lines()

    response = await client.post(url(endpoint))

    [record] = lines("ingest.accepted")
    assert record["request_id"] == response.headers["x-request-id"]


async def test_concurrent_requests_do_not_mix_request_ids(
    client: AsyncClient, admin_client: AsyncClient, log_lines: Capture
) -> None:
    endpoint = await create_endpoint(admin_client)
    lines = log_lines()

    responses = await asyncio.gather(
        *(
            client.post(url(endpoint), headers={"X-Request-ID": f"req_{index}"})
            for index in range(20)
        )
    )

    records = lines("ingest.accepted")
    assert len(records) == 20
    logged = {record["event_id"]: record["request_id"] for record in records}
    assert logged == {r.json()["event_id"]: r.headers["x-request-id"] for r in responses}
    assert sorted(logged.values()) == sorted(f"req_{index}" for index in range(20))


async def test_no_request_id_after_the_request(client: AsyncClient, log_lines: Capture) -> None:
    lines = log_lines()

    await client.get("/health", headers={"X-Request-ID": "req_42"})
    logging.getLogger("app.test").info("test.later")

    [record] = lines("test.later")
    assert "request_id" not in record


# The written output and `LOG_LEVEL`


@pytest.mark.parametrize(("level", "expected"), [("INFO", 1), ("WARNING", 0)])
async def test_output_and_level(
    client: AsyncClient,
    admin_client: AsyncClient,
    settings: Settings,
    capsys: pytest.CaptureFixture[str],
    level: str,
    expected: int,
) -> None:
    endpoint = await create_endpoint(admin_client)
    capsys.readouterr()
    configure_logging(settings.model_copy(update={"log_level": level}), "api")

    assert (await client.post(url(endpoint))).status_code == 202

    output = capsys.readouterr()
    records = [json.loads(line) for line in output.out.splitlines()]
    found = [r for r in records if r["message"] == "ingest.accepted"]
    assert [(r["level"], r["service"]) for r in found] == [("INFO", "api")] * expected
    assert output.err == ""


# The HTTP server's records, against a real Uvicorn


@pytest.fixture(params=["default_log_config", "no_log_config"])
def server_config(request: pytest.FixtureRequest) -> dict[str, Any]:
    return {} if request.param == "default_log_config" else {"log_config": None}


async def test_server_records_are_json_and_written_once(
    settings: Settings, capsys: pytest.CaptureFixture[str], server_config: dict[str, Any]
) -> None:
    info = settings.model_copy(update={"log_level": "INFO"})

    async with served_app(info, capsys, **server_config) as served:
        async with AsyncClient(base_url=served.url) as sender:
            response = await sender.get("/health", headers={"X-Request-ID": "req_42"})
        records = served.records()

        assert response.status_code == 200
        assert served.err == ""
    [access] = [r for r in records if r["logger"] == "uvicorn.access"]
    assert "GET /health" in access["message"]
    assert (access["service"], access["request_id"]) == ("api", "req_42")
    [startup] = [r for r in records if r["message"] == "Application startup complete."]
    assert (startup["logger"], startup["service"]) == ("uvicorn.error", "api")
    assert "request_id" not in startup
    # Uvicorn attaches an ANSI-coloured copy of some messages: not a member of the fixed set.
    assert all("color_message" not in r for r in records)


async def test_access_record_of_an_ingest_request_is_redacted(
    admin_client: AsyncClient,
    settings: Settings,
    capsys: pytest.CaptureFixture[str],
    server_config: dict[str, Any],
) -> None:
    endpoint = await create_endpoint(admin_client)
    debug = settings.model_copy(update={"log_level": "DEBUG"})

    async with served_app(debug, capsys, **server_config) as served:
        async with AsyncClient(base_url=served.url) as sender:
            response = await sender.post(
                f"{url(endpoint)}?api_key=q-secret", headers={"X-Request-ID": "req_42"}
            )
        records = served.records()
        written = served.out + served.err

    assert response.status_code == 202
    [access] = [r for r in records if r["logger"] == "uvicorn.access"]
    assert "/ingest/[REDACTED]" in access["message"]
    assert access["request_id"] == "req_42"
    [outcome] = [r for r in records if r["message"] == "ingest.accepted"]
    assert outcome["event_id"] == str(uuid.UUID(response.json()["event_id"]))
    for value in (endpoint["token"], "q-secret"):
        assert value not in written


async def test_server_access_records_follow_log_level(
    settings: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    """Uvicorn pins its loggers to INFO; `LOG_LEVEL` must still win."""
    warning = settings.model_copy(update={"log_level": "WARNING"})

    async with served_app(warning, capsys) as served:
        async with AsyncClient(base_url=served.url) as sender:
            assert (await sender.get("/health")).status_code == 200
        assert served.out == ""
        assert served.err == ""
