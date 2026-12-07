"""The outbound request. Never lets an HTTPX exception text (it holds the URL) escape."""

import asyncio
import time
from dataclasses import replace
from datetime import UTC, datetime

import httpx
from cryptography.fernet import InvalidToken

from app import __version__
from app.config import Settings
from app.crypto import decrypt_secret
from app.deliveries.models import AttemptOutcome
from app.url_safety import UrlRejected, validate_destination_url
from app.worker.claim import Job
from app.worker.results import (
    EXCERPT_MAX_BYTES,
    AttemptResult,
    make_excerpt,
    result_from_exception,
    result_from_status,
)
from app.worker.retry import parse_retry_after

USER_AGENT = f"WebhookObservatory/{__version__}"
_MAX_CONNECT_SECONDS = 5.0


def build_client(settings: Settings) -> httpx.AsyncClient:
    """One client per worker process.

    No redirects: a `Location` could point at an internal address that was never validated.
    No `trust_env`: the container's proxy variables must not decide where requests go.
    """
    return httpx.AsyncClient(
        follow_redirects=False,
        trust_env=False,
        limits=httpx.Limits(max_connections=settings.worker_batch_size),
    )


def build_headers(job: Job, plaintext_auth: str | None) -> httpx.Headers:
    headers = httpx.Headers()
    if job.auth_header_name is not None and plaintext_auth is not None:
        headers[job.auth_header_name] = plaintext_auth
    # After the auth header and case-insensitive: the system headers always win.
    if job.content_type is not None:
        headers["Content-Type"] = job.content_type
    headers["User-Agent"] = USER_AGENT
    headers["Idempotency-Key"] = str(job.delivery_id)
    headers["X-Webhook-Observatory-Delivery-Id"] = str(job.delivery_id)
    headers["X-Webhook-Observatory-Event-Id"] = str(job.event_id)
    headers["X-Webhook-Observatory-Attempt"] = str(job.attempt_number)
    return headers


async def send(client: httpx.AsyncClient, job: Job, settings: Settings) -> AttemptResult:
    """Validate, decrypt, POST. The result carries everything that is stored about the attempt."""
    try:
        await validate_destination_url(
            job.url,
            allow_private=settings.allow_private_destinations,
            allowed_ports=settings.allowed_destination_ports,
        )
    except UrlRejected as exc:
        return result_from_exception(exc, None)

    plaintext_auth: str | None = None
    if job.auth_header_value_encrypted is not None:
        try:
            plaintext_auth = decrypt_secret(job.auth_header_value_encrypted)
        except InvalidToken as exc:
            return result_from_exception(exc, None)

    headers = build_headers(job, plaintext_auth)
    seconds = job.timeout_ms / 1000
    started = time.monotonic()
    try:
        # HTTPX timeouts apply per operation: a destination dripping one byte at a time would
        # never trip them. The outer deadline bounds the whole exchange, which the lease needs.
        async with (
            asyncio.timeout(seconds),
            client.stream(
                "POST",
                job.url,
                content=job.body,
                headers=headers,
                timeout=httpx.Timeout(seconds, connect=min(_MAX_CONNECT_SECONDS, seconds)),
            ) as response,
        ):
            excerpt = bytearray()
            # Stop reading at 2 KB: a huge or endless body is never buffered.
            async for chunk in response.aiter_bytes():
                excerpt += chunk
                if len(excerpt) >= EXCERPT_MAX_BYTES:
                    break
            status = response.status_code
            retry_after = response.headers.get("retry-after")
    except (httpx.RequestError, TimeoutError) as exc:
        return result_from_exception(exc, _elapsed_ms(started))
    result = result_from_status(status, make_excerpt(bytes(excerpt)), _elapsed_ms(started))
    if result.outcome != AttemptOutcome.RETRYABLE_ERROR:
        return result
    return replace(result, retry_after=parse_retry_after(retry_after, datetime.now(UTC)))


def _elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)
