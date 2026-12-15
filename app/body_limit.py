"""A size limit for every request body outside ingest (which has its own, see `app/events`).

FastAPI reads and parses a route's whole body before it solves the dependencies, so without this
anyone could fill the memory and only then get a `401`.

The limit wraps `receive` and is checked when the application asks for the body: a route that reads
none cannot answer `413`. A pure ASGI middleware for the reason given in `app/request_id.py`.
"""

from fastapi import HTTPException
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.ingest_paths import carries_ingest_token


class BodyLimitMiddleware:
    def __init__(self, app: ASGIApp, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or carries_ingest_token(scope["path"]):
            await self.app(scope, receive, send)
            return
        # The server has already rejected non-numeric values.
        header = Headers(scope=scope).get("content-length")
        declared = None if header is None else int(header)
        seen = 0

        async def limited() -> Message:
            nonlocal seen
            # Before the first byte is read.
            if declared is not None and declared > self.max_bytes:
                raise self._too_large()
            message = await receive()
            if message["type"] == "http.request":
                # The real guarantee: the header may be absent (chunked) or too small.
                seen += len(message.get("body", b""))
                if seen > self.max_bytes:
                    raise self._too_large()
            return message

        await self.app(scope, limited, send)

    @staticmethod
    def _too_large() -> HTTPException:
        # An `HTTPException`: FastAPI turns any other error raised while reading into a 400.
        return HTTPException(413, "The request body exceeds the size limit.")
