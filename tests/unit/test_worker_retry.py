"""The retry policy (ADR-0009): pure, so no database and no clock."""

from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest
from cryptography.fernet import InvalidToken

from app.deliveries.models import AttemptOutcome, DeliveryStatus
from app.url_safety import UrlRejected
from app.worker.results import AttemptResult, result_from_exception, result_from_status
from app.worker.retry import Decision, backoff_seconds, decide, parse_retry_after

NOW = datetime(2026, 12, 7, 12, 0, 0, tzinfo=UTC)
SUCCEEDED = DeliveryStatus.SUCCEEDED
RETRY = DeliveryStatus.RETRY_SCHEDULED
DEAD = DeliveryStatus.DEAD_LETTER


def no_jitter(low: float, high: float) -> float:
    return low


def full_jitter(low: float, high: float) -> float:
    return high


def delay(attempt: int, cap: float = 900, retry_after: float | None = None) -> tuple[float, float]:
    """The shortest and longest delay the policy can give."""
    return tuple(  # type: ignore[return-value]
        backoff_seconds(attempt, base=5, cap=cap, retry_after=retry_after, jitter=jitter)
        for jitter in (no_jitter, full_jitter)
    )


@pytest.mark.parametrize(
    ("attempt", "expected"),
    [(1, (5, 6)), (2, (10, 12)), (3, (20, 24)), (4, (40, 48)), (5, (80, 96)), (6, (160, 192))],
)
def test_delay_doubles(attempt: int, expected: tuple[float, float]) -> None:
    assert delay(attempt) == pytest.approx(expected)


def test_delay_is_capped() -> None:
    assert delay(6, cap=30) == pytest.approx((30, 36))


def test_retries_are_spread_out() -> None:
    delays = [backoff_seconds(1, base=5, cap=900) for _ in range(1000)]

    assert all(5 <= value <= 6 for value in delays)
    assert len(set(delays)) > 1


@pytest.mark.parametrize(
    ("attempt", "retry_after", "expected"),
    [
        (1, 120, (120, 144)),
        (3, 2, (20, 24)),
        (1, 86_400, (900, 1080)),
        (1, float("inf"), (900, 1080)),
    ],
)
def test_retry_after_is_a_capped_minimum(
    attempt: int, retry_after: float, expected: tuple[float, float]
) -> None:
    assert delay(attempt, retry_after=retry_after) == pytest.approx(expected)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("120", 120),
        (" 0 ", 0),
        ("Mon, 07 Dec 2026 12:01:00 GMT", 60),
        ("9" * 400, float("inf")),
        (None, None),
        ("", None),
        ("soon", None),
        ("-5", None),
        ("1.5", None),
        ("\u00b2", None),
        ("5, 10", None),
        ("Mon, 07 Dec 2026 11:59:00 GMT", None),
        # No time zone: not an HTTP-date.
        ("Mon, 07 Dec 2026 12:01:00", None),
    ],
)
def test_retry_after_parsing(value: str | None, expected: float | None) -> None:
    assert parse_retry_after(value, NOW) == expected


@pytest.mark.parametrize(
    ("result", "attempt", "max_attempts", "status", "reason"),
    [
        (result_from_status(204, "", 5), 1, 5, SUCCEEDED, None),
        (result_from_status(200, "", 5), 5, 5, SUCCEEDED, None),
        (result_from_status(500, "", 5), 1, 5, RETRY, None),
        (result_from_status(429, "", 5), 4, 5, RETRY, None),
        (result_from_exception(httpx.ReadTimeout("t"), 5), 1, 2, RETRY, None),
        (result_from_exception(UrlRejected("host_not_resolvable"), None), 1, 3, RETRY, None),
        (result_from_status(500, "", 5), 5, 5, DEAD, "max_attempts_exhausted"),
        (result_from_status(500, "", 5), 1, 1, DEAD, "max_attempts_exhausted"),
        (result_from_status(400, "", 5), 1, 5, DEAD, "non_retryable_response"),
        (result_from_status(302, "", 5), 1, 5, DEAD, "non_retryable_response"),
        (result_from_status(410, "", 5), 5, 5, DEAD, "non_retryable_response"),
        (
            result_from_exception(UrlRejected("non_public_address"), None),
            1,
            5,
            DEAD,
            "destination_rejected",
        ),
        (result_from_exception(InvalidToken(), None), 1, 5, DEAD, "destination_rejected"),
    ],
)
def test_decision(
    result: AttemptResult,
    attempt: int,
    max_attempts: int,
    status: DeliveryStatus,
    reason: str | None,
) -> None:
    decision = decide(result, attempt, max_attempts, base=5, cap=900, jitter=no_jitter)

    assert (decision.status, decision.dead_letter_reason) == (status, reason)
    assert (decision.delay_seconds is not None) == (status == RETRY)


def test_retry_after_reaches_the_delay_but_never_adds_attempts() -> None:
    limited = AttemptResult(
        outcome=AttemptOutcome.RETRYABLE_ERROR, error_code="http_429", retry_after=10
    )

    scheduled = decide(limited, 1, 2, base=5, cap=900, jitter=no_jitter)
    exhausted = decide(limited, 1, 1, base=5, cap=900, jitter=no_jitter)

    assert scheduled == Decision(RETRY, delay_seconds=10)
    assert exhausted == Decision(DEAD, "max_attempts_exhausted")


def test_an_unfinished_attempt_has_no_decision() -> None:
    result = AttemptResult(outcome=AttemptOutcome.IN_PROGRESS, error_code=str(uuid4()))

    with pytest.raises(ValueError, match="not a finished attempt"):
        decide(result, 1, 5, base=5, cap=900)
