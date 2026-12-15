## Context

- `app/api.py` protects `/api/v1` with a router-level dependency. FastAPI's request handler runs, in
  this order: read the body, parse the JSON, solve dependencies (`401`), validate the body (`422`).
- `app/events/ingest.py` declares no body parameter and reads the raw stream itself with a counter.
  That is why ingest is safe and the admin routes are not.
- Middlewares today, outermost first: `RequestIdMiddleware`, `CORSMiddleware` (when configured).

## Goals / Non-Goals

**Goals:** bounded memory per request on every route, including routes added later; the same
problem+json format; no change for legitimate clients.

**Non-Goals:** rate limiting, slow-sender protection, changing the authentication order.

## Decisions

### D1. Wrap `receive`, do not reject up front

```python
class BodyLimitMiddleware:
    def __init__(self, app: ASGIApp, max_bytes: int) -> None: ...

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or carries_ingest_token(scope["path"]):
            return await self.app(scope, receive, send)
        declared = ...   # Content-Length, or None
        seen = 0

        async def limited() -> Message:
            nonlocal seen
            if declared is not None and declared > self.max_bytes:
                raise HTTPException(413, ...)      # before the first byte is read
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > self.max_bytes:
                    raise HTTPException(413, ...)  # chunked: the header is absent
            return message

        await self.app(scope, limited, send)
```

- The check happens when the application asks for the body. A route without a body never asks, so it
  cannot answer `413`, and "declared errors = reachable errors" (`error-responses`) stays true.
- The exception is raised inside the route, so `ExceptionMiddleware` turns it into problem+json
  through the existing handler. FastAPI re-raises `HTTPException` from its body-reading block; any
  other exception type would become a `400`.
- Pure ASGI, not `BaseHTTPMiddleware`, for the reason given in `app/request_id.py`.

Alternatives: a custom `APIRoute` class (not inherited through `include_router`, so a new router could
forget it) and a limit in the hosting proxy (not ours, and absent locally).

### D2. Position

Added before `CORSMiddleware` in `create_app`, with `max_bytes=settings.max_request_body_bytes`, so it sits inside it: a browser can read the `413`, and
the response carries `X-Request-ID`.

### D3. Ingest is recognised with `carries_ingest_token`

The function that already decides what to redact also decides what to exempt. Ingest routes either read
with their own limit or never read the body, so exempting them opens nothing.

### D4. OpenAPI

`install_openapi` adds `413` to each operation that has a `requestBody` and does not declare it yet.
Derived from the document, so a new route cannot forget it.

### D5. The limit is a setting

`max_request_body_bytes: int = Field(default=65_536, gt=0)` in `app/config.py`, next to
`max_ingest_body_bytes` and independent of it. The middleware receives the value as an argument and
reads no configuration itself.

## Transactions and failure behavior

The limit is enforced before the route handler runs, so no session is used and nothing is written.

## Risks / Trade-offs

- [The client may still be sending when the `413` goes out] → Uvicorn stops buffering unread data at
  its flow-control limit; memory stays flat (measured: 95 MB). The `413` is on the wire, but the server
  then closes the connection, so a client that is still uploading may report a reset instead.
- [64 KiB is also too small for something legitimate one day] → raise `MAX_REQUEST_BODY_BYTES`.
- [A very large value brings the problem back] → the safe value is the default; documented.
- [Deeply nested JSON under 64 KiB still answers `400`, an undeclared status] → existing behavior of
  FastAPI, harmless; noted, not changed here.

## Prototype results

On a throwaway copy: the existing suite stayed green; 30 MB declared and 1 MB chunked → `413`; exactly
65,536 bytes → `201`; 65,537 → `413`; `GET` with a 1 MB body → `200`; ingest unchanged.
