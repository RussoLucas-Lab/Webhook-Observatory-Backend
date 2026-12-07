import asyncio
import time
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from ipaddress import IPv4Address, IPv6Address, ip_address
from uuid import uuid4

import httpx
import pytest
import respx
from cryptography.fernet import Fernet

from app import url_safety
from app.config import Settings
from app.crypto import encrypt_secret
from app.deliveries.models import AttemptOutcome
from app.url_safety import UrlRejected
from app.worker.claim import Job
from app.worker.sender import USER_AGENT, build_client, send

URL = "https://hooks.example.com/orders"


@pytest.fixture
def settings() -> Settings:
    return Settings(
        database_url="postgresql+asyncpg://u:p@127.0.0.1:1/db",
        allow_private_destinations=False,
        allowed_destination_ports="80,443,8080,8443",
    )


@pytest.fixture(autouse=True)
def public_dns(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, str]]:
    """Every host resolves to the address in the returned table, public by default."""
    table: dict[str, str] = {}

    async def resolve(host: str, port: int) -> list[IPv4Address | IPv6Address]:
        return [ip_address(table.get(host, "93.184.215.14"))]

    monkeypatch.setattr(url_safety, "resolve_host", resolve)
    yield table


@pytest.fixture
async def client(settings: Settings) -> AsyncIterator[httpx.AsyncClient]:
    async with build_client(settings) as http:
        yield http


def make_job(**changes: object) -> Job:
    values: dict[str, object] = {
        "delivery_id": uuid4(),
        "event_id": uuid4(),
        "attempt_number": 1,
        "max_attempts": 5,
        "body": b'{ "b":1,  "a" :2 }',
        "content_type": "application/json",
        "url": URL,
        "timeout_ms": 5000,
        "auth_header_name": None,
        "auth_header_value_encrypted": None,
    }
    return Job(**(values | changes))  # type: ignore[arg-type]


# Request


@pytest.mark.parametrize(
    "body", [b'{ "b":1,  "a" :2 }', bytes([0x00, 0xFF, 0xFE, 0x80, 0x0A]), b""]
)
async def test_body_is_sent_byte_for_byte(
    client: httpx.AsyncClient, settings: Settings, body: bytes
) -> None:
    with respx.mock:
        route = respx.post(URL).respond(200)

        await send(client, make_job(body=body), settings)

    assert route.calls.last.request.content == body


async def test_headers(client: httpx.AsyncClient, settings: Settings) -> None:
    job = make_job()
    with respx.mock:
        route = respx.post(URL).respond(200)

        await send(client, job, settings)

    headers = route.calls.last.request.headers
    assert headers["content-type"] == "application/json"
    assert headers["idempotency-key"] == str(job.delivery_id)
    assert headers["x-webhook-observatory-delivery-id"] == str(job.delivery_id)
    assert headers["x-webhook-observatory-event-id"] == str(job.event_id)
    assert headers["x-webhook-observatory-attempt"] == "1"
    assert headers["user-agent"] == USER_AGENT
    assert USER_AGENT.startswith("WebhookObservatory/")
    assert "authorization" not in headers
    assert "x-request-id" not in headers


async def test_no_content_type_when_the_event_had_none(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    with respx.mock:
        route = respx.post(URL).respond(200)

        await send(client, make_job(content_type=None, body=b""), settings)

    assert "content-type" not in route.calls.last.request.headers
    assert route.calls.last.request.content == b""


async def test_auth_header_is_sent_decrypted(client: httpx.AsyncClient, settings: Settings) -> None:
    job = make_job(
        auth_header_name="X-Hook-Key",
        auth_header_value_encrypted=encrypt_secret("dest-secret-123"),
    )
    with respx.mock:
        route = respx.post(URL).respond(200)

        await send(client, job, settings)

    assert route.calls.last.request.headers["x-hook-key"] == "dest-secret-123"


async def test_system_headers_win_over_the_auth_header(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    job = make_job(
        auth_header_name="idempotency-key",
        auth_header_value_encrypted=encrypt_secret("forged"),
    )
    with respx.mock:
        route = respx.post(URL).respond(200)

        await send(client, job, settings)

    assert route.calls.last.request.headers["idempotency-key"] == str(job.delivery_id)


async def test_unreadable_auth_header_sends_nothing(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    foreign = Fernet(Fernet.generate_key()).encrypt(b"secret")
    job = make_job(auth_header_name="X-Hook-Key", auth_header_value_encrypted=foreign)
    with respx.mock(assert_all_called=False) as router:
        route = router.post(URL).respond(200)

        result = await send(client, job, settings)

    assert route.call_count == 0
    assert result.outcome == AttemptOutcome.PERMANENT_ERROR
    assert result.error_code == "auth_header_unreadable"
    assert result.duration_ms is None
    assert result.http_status is None


async def test_redirects_are_not_followed(client: httpx.AsyncClient, settings: Settings) -> None:
    target = "http://169.254.169.254/latest/meta-data/"
    with respx.mock(assert_all_called=False) as router:
        router.post(URL).respond(302, headers={"Location": target})
        metadata = router.get(target).respond(200)
        metadata_post = router.post(target).respond(200)

        result = await send(client, make_job(), settings)

    assert not metadata.called
    assert not metadata_post.called
    assert result.http_status == 302
    assert result.outcome == AttemptOutcome.PERMANENT_ERROR
    assert result.error_code == "http_302"


async def test_proxy_environment_is_ignored(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:3128")
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.invalid:3128")

    async with build_client(settings) as http:
        # Mounted proxies would show up as extra transports.
        assert http._mounts == {}
        assert http.trust_env is False
        assert http.follow_redirects is False


# Results


async def test_success_is_recorded_with_excerpt_and_duration(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    with respx.mock:
        respx.post(URL).respond(200, content=b'{"ok":true}')

        result = await send(client, make_job(), settings)

    assert result.outcome == AttemptOutcome.SUCCESS
    assert result.http_status == 200
    assert result.excerpt == '{"ok":true}'
    assert result.error_code is None
    assert result.duration_ms is not None
    assert result.duration_ms >= 0


async def test_large_response_is_cut(client: httpx.AsyncClient, settings: Settings) -> None:
    with respx.mock:
        respx.post(URL).respond(200, content=b"x" * 5_000_000)

        result = await send(client, make_job(), settings)

    assert result.excerpt == "x" * 2048


async def test_non_utf8_response(client: httpx.AsyncClient, settings: Settings) -> None:
    with respx.mock:
        respx.post(URL).respond(500, content=bytes([0x6F, 0x6B, 0x00, 0xFF]))

        result = await send(client, make_job(), settings)

    assert result.excerpt == "ok��"
    assert result.outcome == AttemptOutcome.RETRYABLE_ERROR


async def test_connect_error_message_has_no_url(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    with respx.mock:
        respx.post(URL).mock(side_effect=httpx.ConnectError(f"refused by {URL}"))

        result = await send(client, make_job(), settings)

    assert result.error_code == "connect_error"
    assert result.outcome == AttemptOutcome.RETRYABLE_ERROR
    assert result.http_status is None
    assert result.excerpt is None
    assert result.error_message is not None
    assert "hooks.example.com" not in result.error_message


async def test_slow_answer_times_out(client: httpx.AsyncClient, settings: Settings) -> None:
    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(3)
        return httpx.Response(200)

    with respx.mock:
        respx.post(URL).mock(side_effect=slow)
        started = time.monotonic()

        result = await send(client, make_job(timeout_ms=300), settings)

    assert time.monotonic() - started < 1.5
    assert result.error_code == "timeout"
    assert result.outcome == AttemptOutcome.RETRYABLE_ERROR
    assert result.http_status is None


async def test_dripping_body_is_bounded_by_the_total_deadline(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    class Drip(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            for _ in range(100):
                await asyncio.sleep(0.1)
                yield b"."

    with respx.mock:
        respx.post(URL).mock(return_value=httpx.Response(200, stream=Drip()))
        started = time.monotonic()

        result = await send(client, make_job(timeout_ms=500), settings)

    assert time.monotonic() - started < 2
    assert result.error_code == "timeout"


# Retry-After


@pytest.mark.parametrize(
    ("status", "header", "expected"),
    [
        (429, "120", 120),
        (503, "soon", None),
        (503, None, None),
        # A permanent failure is not postponed: the header is not even read.
        (400, "10", None),
        (200, "10", None),
    ],
)
async def test_retry_after(
    client: httpx.AsyncClient,
    settings: Settings,
    status: int,
    header: str | None,
    expected: float | None,
) -> None:
    headers = {} if header is None else {"Retry-After": header}
    with respx.mock:
        respx.post(URL).respond(status, headers=headers)

        result = await send(client, make_job(), settings)

    assert result.retry_after == expected


async def test_retry_after_as_an_http_date(client: httpx.AsyncClient, settings: Settings) -> None:
    later = format_datetime(datetime.now(UTC) + timedelta(seconds=60), usegmt=True)
    with respx.mock:
        respx.post(URL).respond(503, headers={"Retry-After": later})

        result = await send(client, make_job(), settings)

    # An HTTP-date has whole seconds.
    assert result.retry_after == pytest.approx(60, abs=2)


# URL validation at send time


async def test_unresolvable_host_sends_nothing_and_is_retryable(
    client: httpx.AsyncClient, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fail(host: str, port: int) -> list[IPv4Address | IPv6Address]:
        raise UrlRejected("host_not_resolvable")

    monkeypatch.setattr(url_safety, "resolve_host", fail)
    with respx.mock(assert_all_called=False) as router:
        route = router.post(URL).respond(200)

        result = await send(client, make_job(), settings)

    assert route.call_count == 0
    assert result.outcome == AttemptOutcome.RETRYABLE_ERROR
    assert result.error_code == "dns_error"
    assert result.error_message is not None
    assert "hooks.example.com" not in result.error_message
    assert result.duration_ms is None


async def test_url_now_private_sends_nothing(
    client: httpx.AsyncClient, settings: Settings, public_dns: dict[str, str]
) -> None:
    public_dns["hooks.example.com"] = "10.0.0.5"
    with respx.mock(assert_all_called=False) as router:
        route = router.post(URL).respond(200)

        result = await send(client, make_job(), settings)

    assert route.call_count == 0
    assert result.outcome == AttemptOutcome.PERMANENT_ERROR
    assert result.error_code == "url_rejected"
    assert result.error_message is not None
    assert "10.0.0.5" not in result.error_message
    assert "hooks.example.com" not in result.error_message
    assert result.http_status is None
    assert result.duration_ms is None


async def test_private_destination_is_allowed_in_local_development(
    client: httpx.AsyncClient, settings: Settings, public_dns: dict[str, str]
) -> None:
    public_dns["httpbin"] = "172.18.0.4"
    local = settings.model_copy(update={"allow_private_destinations": True})
    with respx.mock:
        route = respx.post("http://httpbin:8080/status/200").respond(200)

        result = await send(client, make_job(url="http://httpbin:8080/status/200"), local)

    assert route.called
    assert result.outcome == AttemptOutcome.SUCCESS
