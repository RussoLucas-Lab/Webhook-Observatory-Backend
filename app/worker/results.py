"""What happened in one attempt. Pure functions, no I/O. What it means for the delivery is
decided in `app.worker.retry`.

Error messages are fixed texts per code. Exception texts from HTTPX are never stored or logged:
they contain the destination URL, which may embed a token.
"""

from dataclasses import dataclass

import httpx
from cryptography.fernet import InvalidToken

from app.deliveries.models import AttemptOutcome
from app.url_safety import UrlRejected

EXCERPT_MAX_BYTES = 2048

CODE_TIMEOUT = "timeout"
CODE_CONNECT_ERROR = "connect_error"
CODE_REQUEST_ERROR = "request_error"
CODE_URL_REJECTED = "url_rejected"
CODE_AUTH_UNREADABLE = "auth_header_unreadable"
CODE_DNS_ERROR = "dns_error"
# Written by lease recovery (`app.worker.claim`), not by an attempt that reported back.
CODE_LEASE_EXPIRED = "lease_expired"

_RETRYABLE_STATUSES = frozenset({408, 425, 429})

ERROR_MESSAGES = {
    CODE_TIMEOUT: "Request timed out.",
    CODE_CONNECT_ERROR: "Could not connect to the destination.",
    CODE_REQUEST_ERROR: "The request failed.",
    CODE_AUTH_UNREADABLE: "The stored auth header could not be decrypted.",
    CODE_DNS_ERROR: "The destination host could not be resolved.",
    CODE_LEASE_EXPIRED: "The worker did not report a result before its lease expired.",
}
_STATUS_MESSAGES = {
    AttemptOutcome.RETRYABLE_ERROR: "The destination answered with a retryable error status.",
    AttemptOutcome.PERMANENT_ERROR: "The destination answered with a non-retryable status.",
}


@dataclass(frozen=True)
class AttemptResult:
    outcome: AttemptOutcome
    http_status: int | None = None
    error_code: str | None = None
    error_message: str | None = None
    excerpt: str | None = None
    # `None` when no request was sent.
    duration_ms: int | None = None
    # Seconds asked for by the destination's `Retry-After`. Not stored.
    retry_after: float | None = None


def classify_status(status: int) -> tuple[AttemptOutcome, str | None]:
    """Outcome and `error_code` for an HTTP status."""
    if 200 <= status < 300:
        return AttemptOutcome.SUCCESS, None
    if status in _RETRYABLE_STATUSES or 500 <= status < 600:
        return AttemptOutcome.RETRYABLE_ERROR, f"http_{status}"
    return AttemptOutcome.PERMANENT_ERROR, f"http_{status}"


def classify_exception(exc: BaseException) -> tuple[AttemptOutcome, str]:
    """Outcome and `error_code` for an error raised while preparing or sending a request."""
    # TimeoutError: the outer deadline of `sender.send`. Checked before ConnectError because a
    # connect timeout is a timeout.
    if isinstance(exc, httpx.TimeoutException | TimeoutError):
        return AttemptOutcome.RETRYABLE_ERROR, CODE_TIMEOUT
    if isinstance(exc, httpx.ConnectError):
        return AttemptOutcome.RETRYABLE_ERROR, CODE_CONNECT_ERROR
    if isinstance(exc, httpx.RequestError):
        return AttemptOutcome.RETRYABLE_ERROR, CODE_REQUEST_ERROR
    if isinstance(exc, UrlRejected):
        # A DNS failure is transient. A host that does resolve, to a refused address, is not.
        if exc.reason == "host_not_resolvable":
            return AttemptOutcome.RETRYABLE_ERROR, CODE_DNS_ERROR
        return AttemptOutcome.PERMANENT_ERROR, CODE_URL_REJECTED
    if isinstance(exc, InvalidToken):
        return AttemptOutcome.PERMANENT_ERROR, CODE_AUTH_UNREADABLE
    raise TypeError("not an expected delivery error")


def result_from_status(status: int, excerpt: str, duration_ms: int) -> AttemptResult:
    outcome, code = classify_status(status)
    return AttemptResult(
        outcome=outcome,
        http_status=status,
        error_code=code,
        error_message=None if code is None else _STATUS_MESSAGES[outcome],
        excerpt=excerpt,
        duration_ms=duration_ms,
    )


def result_from_exception(exc: BaseException, duration_ms: int | None) -> AttemptResult:
    """`duration_ms` is `None` when the error happened before any request was sent."""
    outcome, code = classify_exception(exc)
    if code == CODE_URL_REJECTED and isinstance(exc, UrlRejected):
        # The reason code only, never the URL or a resolved address.
        message = f"Destination URL rejected: {exc.reason}."
    else:
        message = ERROR_MESSAGES[code]
    return AttemptResult(
        outcome=outcome, error_code=code, error_message=message, duration_ms=duration_ms
    )


def make_excerpt(body: bytes) -> str:
    """At most 2048 characters from the first 2048 bytes, safe to store in a PostgreSQL `text`."""
    text = body[:EXCERPT_MAX_BYTES].decode("utf-8", errors="replace")
    # PostgreSQL `text` rejects NUL.
    return text.replace("\x00", "�")[:EXCERPT_MAX_BYTES]
