"""The demo in the OpenAPI document, and its absence when the mode is off."""

from typing import Any

import pytest

from app.config import Settings
from app.main import create_app

HTTP_METHODS = {"get", "put", "post", "delete", "patch"}
EXEMPT = {("get", "/health"), ("post", "/demo/receivers/{scenario}")}
DEMO_ROUTES = {("post", "/demo/webhooks"), ("post", "/demo/receivers/{scenario}")}


def build(demo_mode: bool) -> dict[str, Any]:
    return create_app(
        Settings(
            database_url="postgresql+asyncpg://u:p@127.0.0.1:1/db",
            readonly_api_key="read-only-key-that-is-long-enough-0123456789",
            demo_mode=demo_mode,
        )
    ).openapi()


@pytest.fixture(scope="module")
def demo() -> dict[str, Any]:
    return build(True)


@pytest.fixture(scope="module")
def normal() -> dict[str, Any]:
    return build(False)


def operations(document: dict[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    return {
        (method, path): operation
        for path, item in document["paths"].items()
        for method, operation in item.items()
        if method in HTTP_METHODS
    }


def test_demo_routes_need_no_credential(demo: dict[str, Any]) -> None:
    for key in DEMO_ROUTES:
        assert not operations(demo)[key].get("security")
    assert "422" not in operations(demo)[("post", "/demo/receivers/{scenario}")]["responses"]


def test_429_is_declared_where_it_can_happen(demo: dict[str, Any]) -> None:
    for key, operation in operations(demo).items():
        if key in EXEMPT:
            assert "429" not in operation["responses"], key
        else:
            schema = operation["responses"]["429"]["content"]["application/problem+json"]["schema"]
            assert schema == {"$ref": "#/components/schemas/ProblemDetail"}, key


def test_off_mode_document_does_not_mention_the_demo(
    demo: dict[str, Any], normal: dict[str, Any]
) -> None:
    assert not [path for path in normal["paths"] if path.startswith("/demo")]
    assert not [key for key, op in operations(normal).items() if "429" in op["responses"]]
    # Apart from the two demo routes and the `429`, both documents are the same.
    assert set(operations(demo)) - set(operations(normal)) == DEMO_ROUTES
    for key, operation in operations(normal).items():
        with_429 = operations(demo)[key]
        responses = {k: v for k, v in with_429["responses"].items() if k != "429"}
        assert {**with_429, "responses": responses} == operation
