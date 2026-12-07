"""What happens to a delivery after an attempt, and how long to wait. Pure functions, no I/O.

See ADR-0009. `app.worker.results` says what happened; this module decides what to do about it.
"""

import random
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from email.utils import parsedate_to_datetime

from app.deliveries.models import AttemptOutcome, DeliveryStatus
from app.worker.results import CODE_AUTH_UNREADABLE, CODE_URL_REJECTED, AttemptResult

# Delivery `dead_letter_reason` values.
REASON_NON_RETRYABLE = "non_retryable_response"
REASON_DESTINATION_REJECTED = "destination_rejected"
REASON_MAX_ATTEMPTS_EXHAUSTED = "max_attempts_exhausted"

# Extra random wait, as a fraction of the delay.
JITTER_RATIO = 0.2

# `random.uniform`, or a fixed function in tests.
Jitter = Callable[[float, float], float]

# ASCII digits only: `str.isdigit` also accepts characters such as "²".
_DELAY_SECONDS = re.compile(r"[0-9]+")


@dataclass(frozen=True)
class Decision:
    status: DeliveryStatus  # succeeded | retry_scheduled | dead_letter
    dead_letter_reason: str | None = None
    delay_seconds: float | None = None  # only for retry_scheduled


def parse_retry_after(value: str | None, now: datetime) -> float | None:
    """Seconds asked for by a `Retry-After` header, or `None` when absent or not usable.

    The value is chosen by a third party: nothing here may raise on it.
    """
    if value is None:
        return None
    value = value.strip()
    if _DELAY_SECONDS.fullmatch(value):
        # `float`, not `int`: a huge number becomes a big float (or inf) and the cap handles it.
        return float(value)
    try:
        seconds = (parsedate_to_datetime(value) - now).total_seconds()
    # TypeError: a date without a time zone cannot be compared with `now`.
    except (ValueError, TypeError, OverflowError):
        return None
    return seconds if seconds >= 0 else None


def backoff_seconds(
    attempt_number: int,
    *,
    base: float,
    cap: float,
    retry_after: float | None = None,
    jitter: Jitter = random.uniform,
) -> float:
    """Wait after failed attempt `attempt_number` (1-based).

    Exponential and capped; never earlier than `Retry-After` asked (itself capped); jitter on top
    so that deliveries which failed together do not come back together.
    """
    delay = min(cap, base * 2 ** (attempt_number - 1))
    if retry_after is not None:
        delay = max(delay, min(retry_after, cap))
    return delay + jitter(0.0, JITTER_RATIO * delay)


def decide(
    result: AttemptResult,
    attempt_number: int,
    max_attempts: int,
    *,
    base: float,
    cap: float,
    jitter: Jitter = random.uniform,
) -> Decision:
    """The delivery's next state. `max_attempts` is the delivery's own snapshot."""
    match result.outcome:
        case AttemptOutcome.SUCCESS:
            return Decision(DeliveryStatus.SUCCEEDED)
        case AttemptOutcome.RETRYABLE_ERROR:
            if attempt_number >= max_attempts:
                return Decision(DeliveryStatus.DEAD_LETTER, REASON_MAX_ATTEMPTS_EXHAUSTED)
            delay = backoff_seconds(
                attempt_number,
                base=base,
                cap=cap,
                retry_after=result.retry_after,
                jitter=jitter,
            )
            return Decision(DeliveryStatus.RETRY_SCHEDULED, delay_seconds=delay)
        case AttemptOutcome.PERMANENT_ERROR:
            if result.error_code in (CODE_URL_REJECTED, CODE_AUTH_UNREADABLE):
                return Decision(DeliveryStatus.DEAD_LETTER, REASON_DESTINATION_REJECTED)
            return Decision(DeliveryStatus.DEAD_LETTER, REASON_NON_RETRYABLE)
        case _:
            raise ValueError(f"{result.outcome} is not a finished attempt")
