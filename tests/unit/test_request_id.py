import uuid
from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient, Response
from starlette.types import Message, Receive, Scope, Send

from app.log_context import current_context
from app.request_id import RequestIdMiddleware


async def inner_app(scope: Scope, receive: Receive, send: Send) -> None:
    """Answers with the id it finds in the log context and in the scope state."""
    body = f"{current_context().get('request_id')} {scope['state']['request_id']}".encode()
    headers = [(b"content-type", b"text/plain")]
    if scope["path"] == "/own-header":
        headers.append((b"x-request-id", b"set-by-the-app"))
    await send({"type": "http.response.start", "status": 200, "headers": headers})
    await send({"type": "http.response.body", "body": body})


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=RequestIdMiddleware(inner_app))
    async with AsyncClient(transport=transport, base_url="http://test") as http:
        yield http


def request_id(response: Response) -> str:
    assert response.status_code == 200
    [value] = response.headers.get_list("x-request-id")
    # The application saw the same id, in the log context and in the state.
    assert response.text == f"{value} {value}"
    return value


def assert_generated(value: str) -> None:
    assert str(uuid.UUID(value)) == value


async def test_generated_when_absent_and_different_every_time(client: AsyncClient) -> None:
    first, second = request_id(await client.get("/")), request_id(await client.get("/"))

    assert_generated(first)
    assert_generated(second)
    assert first != second


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("X-Request-ID", "req_42.a-B"),
        ("x-request-id", "req_42"),
        ("X-Request-ID", "a" * 64),
        ("X-Request-ID", "7"),
    ],
)
async def test_valid_id_is_reused(client: AsyncClient, name: str, value: str) -> None:
    assert request_id(await client.get("/", headers={name: value})) == value


@pytest.mark.parametrize("value", ["a" * 65, "a b", 'id"x', '{"a":1}', "id;drop", "", "caf\u00e9"])
async def test_unusable_id_is_replaced(client: AsyncClient, value: str) -> None:
    response = await client.get("/", headers=[(b"x-request-id", value.encode("latin-1"))])

    assert_generated(request_id(response))
    if value:
        assert value not in str(response.headers)


async def test_repeated_header_is_replaced(client: AsyncClient) -> None:
    headers = [("X-Request-ID", "req_1"), ("X-Request-ID", "req_2")]

    assert_generated(request_id(await client.get("/", headers=headers)))


async def test_one_header_even_when_the_application_sets_its_own(client: AsyncClient) -> None:
    response = await client.get("/own-header", headers={"X-Request-ID": "req_42"})

    assert request_id(response) == "req_42"


async def test_context_is_clear_after_the_request(client: AsyncClient) -> None:
    await client.get("/", headers={"X-Request-ID": "req_42"})

    assert dict(current_context()) == {}


async def test_other_scopes_pass_through_untouched() -> None:
    seen: list[tuple[Scope, Receive, Send, dict[str, object]]] = []

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        seen.append((scope, receive, send, dict(current_context())))

    async def receive() -> Message:
        return {"type": "lifespan.startup"}

    async def send(message: Message) -> None:
        pass

    scope: Scope = {"type": "lifespan"}
    await RequestIdMiddleware(app)(scope, receive, send)

    assert seen == [(scope, receive, send, {})]
    assert scope == {"type": "lifespan"}
