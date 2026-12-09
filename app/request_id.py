"""One id per HTTP request: returned as `X-Request-ID` and added to the request's log records.

A pure ASGI middleware, not `BaseHTTPMiddleware`: that one runs the application in another task
and relays the response through a stream, and the ingest route reads the raw body stream itself.
"""

import re
import uuid

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.log_context import bind_context

REQUEST_ID_HEADER = "X-Request-ID"
# A client's value is echoed in a header and written on every log line: bounded, closed alphabet.
_VALID = re.compile(r"[A-Za-z0-9._-]{1,64}")


def _client_request_id(scope: Scope) -> str | None:
    """The caller's id, if there is exactly one and it is usable. Never a reason to reject."""
    values = Headers(scope=scope).getlist(REQUEST_ID_HEADER)
    if len(values) == 1 and _VALID.fullmatch(values[0]):
        return values[0]
    return None


class RequestIdMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request_id = _client_request_id(scope) or str(uuid.uuid4())
        # Also kept in the scope: the handler of unhandled errors runs outside this middleware.
        scope.setdefault("state", {})["request_id"] = request_id

        async def send_with_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                # Set, not append: exactly one, whatever the application added.
                MutableHeaders(scope=message)[REQUEST_ID_HEADER] = request_id
            await send(message)

        # The route and everything it awaits run in this task, so they all see the id. Uvicorn
        # writes its access record from inside `send`, so that record gets it too.
        with bind_context(request_id=request_id):
            await self.app(scope, receive, send_with_id)
