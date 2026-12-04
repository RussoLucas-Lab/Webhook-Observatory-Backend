"""What an attempt produced and what that means for the delivery. Pure functions, no I/O.

Error messages are fixed texts per code. Exception texts from HTTPX are never stored or logged:
they contain the destination URL, which may embed a token.
"""

from dataclasses import dataclass

import httpx
from cryptography.fernet import InvalidToken

from app.deliveries.models import AttemptOutcome, DeliveryStatus
from app.url_safety import UrlRejected

EXCERPT_MAX_BYTES = 2048

# Delivery `dead_letter_reason` values produced by this module.
REASON_NON_RETRYABLE = "non_retryable_response"
REASON_DESTINATION_REJECTED = "destination_rejected"
# Until `add-retries-and-dead-letter`: a retryable failure ends the delivery after one attempt.
REASON_RETRIES_NOT_ENABLED = "retries_not_enabled"

CODE_TIMEOUT = "timeout"
CODE_CONNECT_ERROR = "connect_error"
CODE_REQUEST_ERROR = "request_error"
CODE_URL_REJECTED = "url_rejected"
CODE_AUTH_UNREADABLE = "auth_header_unreadable"

_RETRYABLE_STATUSES = frozenset({408, 425, 429})

ERROR_MESSAGES = {
    CODE_TIMEOUT: "Request timed out.",
    CODE_CONNECT_ERROR: "Could not connect to the destination.",
    CODE_REQUEST_ERROR: "The request failed.",
    CODE_AUTH_UNREADABLE: "The stored auth header could not be decrypted.",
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
    if isinstance(exc, UrlRejected):
        # The reason code only, never the URL or a resolved address.
        message = f"Destination URL rejected: {exc.reason}."
    else:
        message = ERROR_MESSAGES[code]
    return AttemptResult(
        outcome=outcome, error_code=code, error_message=message, duration_ms=duration_ms
    )


def delivery_outcome(result: AttemptResult) -> tuple[DeliveryStatus, str | None]:
    """The delivery's final status and `dead_letter_reason` after an attempt."""
    match result.outcome:
        case AttemptOutcome.SUCCESS:
            return DeliveryStatus.SUCCEEDED, None
        case AttemptOutcome.RETRYABLE_ERROR:
            return DeliveryStatus.DEAD_LETTER, REASON_RETRIES_NOT_ENABLED
        case AttemptOutcome.PERMANENT_ERROR:
            if result.error_code in (CODE_URL_REJECTED, CODE_AUTH_UNREADABLE):
                return DeliveryStatus.DEAD_LETTER, REASON_DESTINATION_REJECTED
            return DeliveryStatus.DEAD_LETTER, REASON_NON_RETRYABLE
        case _:
            raise ValueError(f"{result.outcome} is not a finished attempt")


def make_excerpt(body: bytes) -> str:
    """At most 2048 characters from the first 2048 bytes, safe to store in a PostgreSQL `text`."""
    text = body[:EXCERPT_MAX_BYTES].decode("utf-8", errors="replace")
    # PostgreSQL `text` rejects NUL.
    return text.replace("\x00", "�")[:EXCERPT_MAX_BYTES]
