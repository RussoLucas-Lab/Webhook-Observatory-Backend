"""RFC 9457 problem+json: the single error format of the API."""

import logging
from collections.abc import Mapping
from http import HTTPStatus

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException

from app.ingest_paths import REDACTED_INGEST_PATH, carries_ingest_token
from app.log_context import bind_context
from app.request_id import REQUEST_ID_HEADER

logger = logging.getLogger(__name__)

PROBLEM_MEDIA_TYPE = "application/problem+json"


def _instance(path: str) -> str:
    # The ingest token is part of the path: never echo it, whatever the error.
    return REDACTED_INGEST_PATH if carries_ingest_token(path) else path


class FieldError(BaseModel):
    loc: list[str | int]
    msg: str


class ProblemDetail(BaseModel):
    type: str = "about:blank"
    title: str
    status: int
    detail: str
    instance: str
    errors: list[FieldError] | None = None


def problem_response(
    request: Request,
    status: int,
    detail: str,
    *,
    errors: list[FieldError] | None = None,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    problem = ProblemDetail(
        title=HTTPStatus(status).phrase,
        status=status,
        detail=detail,
        # Path only: query strings may carry tokens.
        instance=_instance(request.url.path),
        errors=errors,
    )
    return JSONResponse(
        problem.model_dump(exclude_none=True),
        status_code=status,
        headers=headers,
        media_type=PROBLEM_MEDIA_TYPE,
    )


async def _http_error(request: Request, exc: HTTPException) -> JSONResponse:
    return problem_response(request, exc.status_code, str(exc.detail), headers=exc.headers)


async def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    # Keep only `loc` and `msg`: `input`, `ctx` and `url` can echo submitted secrets.
    errors = [FieldError(loc=list(error["loc"]), msg=error["msg"]) for error in exc.errors()]
    return problem_response(request, 422, "The request failed validation.", errors=errors)


async def _unhandled_error(request: Request, exc: Exception) -> JSONResponse:
    # Log the route template, not the real path: paths can contain tokens.
    route = getattr(request.scope.get("route"), "path", "<unmatched>")
    # Starlette calls this handler from outside every user middleware: the request id is no longer
    # bound, and the response does not pass through `RequestIdMiddleware`. Do both here.
    request_id: str | None = getattr(request.state, "request_id", None)
    with bind_context(request_id=request_id):
        logger.error(
            "request.unhandled_error",
            extra={"method": request.method, "route": route},
            exc_info=exc,
        )
    headers = None if request_id is None else {REQUEST_ID_HEADER: request_id}
    return problem_response(request, 500, "An unexpected error occurred.", headers=headers)


def register_exception_handlers(app: FastAPI) -> None:
    # Starlette's HTTPException also covers the router's own 404 and 405.
    app.add_exception_handler(HTTPException, _http_error)
    app.add_exception_handler(RequestValidationError, _validation_error)
    app.add_exception_handler(Exception, _unhandled_error)
