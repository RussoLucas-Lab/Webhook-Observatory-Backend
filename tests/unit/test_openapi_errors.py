"""How the OpenAPI document describes errors. Scenarios of the `error-responses` capability."""

from typing import Any

import pytest

from app.main import create_app

PROBLEM = "application/problem+json"
HTTP_METHODS = {"get", "put", "post", "delete", "patch"}
CONFLICTS = {
    ("patch", "/api/v1/endpoints/{endpoint_id}"),
    ("put", "/api/v1/endpoints/{endpoint_id}/destinations/{destination_id}"),
    ("delete", "/api/v1/endpoints/{endpoint_id}/destinations/{destination_id}"),
    ("post", "/api/v1/events/{event_id}/replay"),
    ("post", "/api/v1/deliveries/{delivery_id}/cancel"),
}


@pytest.fixture(scope="module")
def document() -> dict[str, Any]:
    return create_app().openapi()


def operations(document: dict[str, Any]) -> list[tuple[str, str, dict[str, Any]]]:
    return [
        (method, path, operation)
        for path, item in document["paths"].items()
        for method, operation in item.items()
        if method in HTTP_METHODS
    ]


def test_problem_schemas_are_published(document: dict[str, Any]) -> None:
    schemas = document["components"]["schemas"]

    assert {"ProblemDetail", "ValidationProblemDetail", "FieldError"} <= set(schemas)
    assert set(schemas["ProblemDetail"]["required"]) == {
        "type",
        "title",
        "status",
        "detail",
        "instance",
    }
    assert "errors" not in schemas["ProblemDetail"]["properties"]
    assert "errors" in schemas["ValidationProblemDetail"]["required"]
    assert set(schemas["FieldError"]["required"]) == {"loc", "msg"}


def test_default_validation_schemas_are_gone(document: dict[str, Any]) -> None:
    schemas = document["components"]["schemas"]

    assert "HTTPValidationError" not in schemas
    assert "ValidationError" not in schemas
    assert "HTTPValidationError" not in str(document["paths"])


def test_errors_are_only_problem_json(document: dict[str, Any]) -> None:
    for method, path, operation in operations(document):
        for status, response in operation["responses"].items():
            if status[0] not in "45":
                continue
            where = f"{method} {path} {status}"
            assert list(response["content"]) == [PROBLEM], where
            ref = response["content"][PROBLEM]["schema"]["$ref"]
            expected = "ValidationProblemDetail" if status == "422" else "ProblemDetail"
            assert ref == f"#/components/schemas/{expected}", where


def test_health_503_is_problem_json(document: dict[str, Any]) -> None:
    responses = document["paths"]["/health"]["get"]["responses"]

    assert list(responses["503"]["content"]) == [PROBLEM]
    assert "401" not in responses


def test_protected_operations_declare_401(document: dict[str, Any]) -> None:
    protected = [
        o for _, _, o in operations(document) if {"AdminApiKey": []} in o.get("security", [])
    ]

    assert protected
    assert all("401" in o["responses"] for o in protected)


def test_operations_with_a_path_id_declare_404(document: dict[str, Any]) -> None:
    with_id = [
        (m, p, o)
        for m, p, o in operations(document)
        if any(
            param["in"] == "path" and param["name"].endswith("_id")
            for param in o.get("parameters", [])
        )
    ]

    assert with_id
    for method, path, operation in with_id:
        assert "404" in operation["responses"], f"{method} {path}"


def test_conflicting_operations_declare_409(document: dict[str, Any]) -> None:
    for method, path in CONFLICTS:
        assert "409" in document["paths"][path][method]["responses"], f"{method} {path}"


def test_every_admin_operation_declares_422(document: dict[str, Any]) -> None:
    admin = [(m, p, o) for m, p, o in operations(document) if p.startswith("/api/v1")]

    assert admin
    for method, path, operation in admin:
        assert "422" in operation["responses"], f"{method} {path}"


def test_ingest_declares_only_reachable_errors(document: dict[str, Any]) -> None:
    responses = document["paths"]["/ingest/{token}"]["post"]["responses"]

    assert {"401", "404", "405", "413", "500"} <= set(responses)
    assert "422" not in responses


def test_every_operation_declares_500(document: dict[str, Any]) -> None:
    for method, path, operation in operations(document):
        assert "500" in operation["responses"], f"{method} {path}"


def test_413_is_declared_exactly_where_there_is_a_body(document: dict[str, Any]) -> None:
    assert any("requestBody" in o for _, _, o in operations(document))
    for method, path, operation in operations(document):
        # Ingest reads the raw stream: a body it limits itself, and does not declare.
        has_body = "requestBody" in operation or path == "/ingest/{token}"
        assert ("413" in operation["responses"]) == has_body, f"{method} {path}"


def test_403_is_declared_exactly_on_admin_writes_and_metrics(document: dict[str, Any]) -> None:
    declared = {(m, p) for m, p, o in operations(document) if "403" in o["responses"]}
    expected = {
        (m, p)
        for m, p, _ in operations(document)
        if (p.startswith("/api/v1/") and m != "get") or (m, p) == ("get", "/metrics")
    }

    assert ("get", "/metrics") in expected
    assert len(expected) > 1
    assert declared == expected
