"""Per-client rate limit of the public demo: a fixed window of one minute, in memory.

One API process only: several replicas would need a shared store (ADR-0016).
A pure ASGI middleware for the reason given in `app/request_id.py`.
"""

import math
import time
from collections.abc import Callable
from dataclasses import dataclass

from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.types import ASGIApp, Receive, Scope, Send

from app.client_ip import client_key
from app.errors import problem_response

WINDOW_SECONDS = 60
# Requests per client and minute. The frontend's busiest screen makes about 60 per tab.
DEMO_WEBHOOK_LIMIT = 10
GENERAL_LIMIT = 240
# Addresses tracked in one window. Further ones share a single counter.
MAX_CLIENTS = 10_000
_OVERFLOW = "overflow"


@dataclass
class _Counts:
    demo_webhooks: int = 0
    general: int = 0


_LIMITS = {"demo_webhooks": DEMO_WEBHOOK_LIMIT, "general": GENERAL_LIMIT}


class FixedWindowLimiter:
    def __init__(
        self, clock: Callable[[], float] = time.monotonic, max_clients: int = MAX_CLIENTS
    ) -> None:
        self._clock = clock
        self._max_clients = max_clients
        self._window = -1
        self.counts: dict[str, _Counts] = {}

    def hit(self, bucket: str, client: str) -> int | None:
        """Count one request. `None` if allowed, else the seconds until the window ends."""
        now = self._clock()
        window = int(now // WINDOW_SECONDS)
        if window != self._window:
            # The whole table goes at once, so memory never grows from one minute to the next.
            self._window = window
            self.counts.clear()
        counts = self.counts.get(client)
        if counts is None:
            if len(self.counts) >= self._max_clients:
                client = _OVERFLOW
            counts = self.counts.setdefault(client, _Counts())
        used = getattr(counts, bucket)
        if used >= _LIMITS[bucket]:
            return max(1, math.ceil((window + 1) * WINDOW_SECONDS - now))
        setattr(counts, bucket, used + 1)
        return None


def bucket_of(scope: Scope) -> str | None:
    """Which limit a request counts against. `None`: it is not limited."""
    method, path = scope["method"], scope["path"]
    if method == "OPTIONS" and "access-control-request-method" in Headers(scope=scope):
        return None
    # The hosting platform calls `/health`; our own worker calls the receivers.
    if path == "/health" and method in ("GET", "HEAD"):
        return None
    if path.startswith("/demo/receivers/") and method == "POST":
        return None
    if path == "/demo/webhooks" and method == "POST":
        return "demo_webhooks"
    return "general"


class RateLimitMiddleware:
    def __init__(
        self, app: ASGIApp, client_ip_header: str, limiter: FixedWindowLimiter | None = None
    ) -> None:
        self.app = app
        self.client_ip_header = client_ip_header
        self.limiter = limiter or FixedWindowLimiter()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and (bucket := bucket_of(scope)) is not None:
            retry_after = self.limiter.hit(bucket, client_key(scope, self.client_ip_header))
            if retry_after is not None:
                # Answered here: an exception raised in a middleware reaches no handler.
                response = problem_response(
                    Request(scope),
                    429,
                    "Too many requests. Try again later.",
                    headers={"Retry-After": str(retry_after)},
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)
