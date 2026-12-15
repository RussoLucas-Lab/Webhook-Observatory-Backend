"""Shared OpenAPI declarations for error responses.

Routes declare the errors they can return with these helpers, so the generated document describes
the real `application/problem+json` bodies (see `app/errors.py`) and not FastAPI's defaults.
"""

from typing import Any

from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi

from app.errors import PROBLEM_MEDIA_TYPE, FieldError, ProblemDetail, ValidationProblemDetail

Responses = dict[int | str, dict[str, Any]]

# Operations that FastAPI would give a default 422 although they can never fail validation.
NO_VALIDATION_ERROR = {("post", "/ingest/{token}"), ("post", "/demo/receivers/{scenario}")}


def problem(description: str, *, validation: bool = False) -> dict[str, Any]:
    name = "ValidationProblemDetail" if validation else "ProblemDetail"
    return {
        "description": description,
        "content": {PROBLEM_MEDIA_TYPE: {"schema": {"$ref": f"#/components/schemas/{name}"}}},
    }


UNAUTHORIZED: Responses = {401: problem("Missing or invalid API key.")}
VALIDATION_ERROR: Responses = {422: problem("The request failed validation.", validation=True)}
INTERNAL_ERROR: Responses = {500: problem("An unexpected error occurred.")}
ADMIN_RESPONSES: Responses = UNAUTHORIZED | VALIDATION_ERROR | INTERNAL_ERROR


def not_found(*resources: str) -> Responses:
    return {404: problem(" / ".join(f"{resource} not found." for resource in resources))}


def conflict(description: str) -> Responses:
    return {409: problem(description)}


def payload_too_large(description: str) -> Responses:
    return {413: problem(description)}


def service_unavailable(description: str) -> Responses:
    return {503: problem(description)}


def _declare_body_limit(schema: dict[str, Any]) -> None:
    """`413` on every operation with a request body (see `app/body_limit.py`).

    Derived from the document, so a new route cannot forget it.
    """
    for path_item in schema["paths"].values():
        for operation in path_item.values():
            if "requestBody" in operation:
                operation["responses"].setdefault("413", problem("Body over the size limit."))


def _declare_read_only_rejection(schema: dict[str, Any]) -> None:
    """`403` where the read-only key is refused (see `app/auth.py`): admin-API writes and metrics.

    Derived from the document, so a new route cannot forget it.
    """
    for path, path_item in schema["paths"].items():
        for method, operation in path_item.items():
            is_write = path.startswith("/api/v1/") and method != "get"
            if is_write or path == "/metrics":
                operation["responses"]["403"] = problem("This API key is read-only.")


def _declare_rate_limit(schema: dict[str, Any]) -> None:
    """`429` on every operation the demo limits (see `app/demo/limits.py`).

    Derived from the document, so a new route cannot forget it.
    """
    for path, path_item in schema["paths"].items():
        if path == "/health" or path.startswith("/demo/receivers/"):
            continue
        for operation in path_item.values():
            operation["responses"].setdefault("429", problem("Too many requests."))


def _register_schemas(schema: dict[str, Any]) -> None:
    schemas: dict[str, Any] = schema.setdefault("components", {}).setdefault("schemas", {})
    for model in (ProblemDetail, ValidationProblemDetail, FieldError):
        json_schema = model.model_json_schema(
            mode="serialization", ref_template="#/components/schemas/{model}"
        )
        schemas.update(json_schema.pop("$defs", {}))
        schemas[model.__name__] = json_schema


def install_openapi(app: FastAPI) -> None:
    def build() -> dict[str, Any]:
        if app.openapi_schema is not None:
            return app.openapi_schema
        schema = get_openapi(
            title=app.title,
            version=app.version,
            openapi_version=app.openapi_version,
            summary=app.summary,
            description=app.description,
            routes=app.routes,
            webhooks=app.webhooks.routes,
            tags=app.openapi_tags,
            servers=app.servers,
            terms_of_service=app.terms_of_service,
            contact=app.contact,
            license_info=app.license_info,
        )
        _register_schemas(schema)
        _declare_body_limit(schema)
        _declare_read_only_rejection(schema)
        if app.state.settings.demo_mode:
            _declare_rate_limit(schema)
        for method, path in NO_VALIDATION_ERROR:
            # The demo's paths exist only in demo mode.
            if path in schema["paths"]:
                schema["paths"][path][method]["responses"].pop("422", None)
        # FastAPI registered these for the default 422 it added to the opted-out operations.
        for name in ("HTTPValidationError", "ValidationError"):
            schema["components"]["schemas"].pop(name, None)
        app.openapi_schema = schema
        return schema

    app.openapi = build  # type: ignore[method-assign]
