"""The metric objects, shared by the API and the worker. See ADR-0013.

Everything is module level, on the default registry:

- `create_app()` runs many times in tests, and registering a name twice raises an error. A module
  is imported once per process.
- Both processes import this module, so each one also exports the other's families at `0`. Each
  fact is counted in exactly one process.

Label names are `result` and `outcome`, and their values come from the two tuples below. Never an
id, token, URL, host, header or part of a body: see `docs/security.md`.
"""

import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from prometheus_client import Counter, Histogram

from app.deliveries.models import AttemptOutcome
from app.worker.results import AttemptResult

INGEST_RESULTS = (
    "accepted",
    "duplicate",
    "not_found",
    "too_large",
    "signature_rejected",
    "error",
)
# What `delivery_attempts.outcome` can hold once an attempt is recorded. A unit test compares it
# with `AttemptOutcome`, so a new outcome cannot go uncounted.
ATTEMPT_OUTCOMES = (
    AttemptOutcome.SUCCESS.value,
    AttemptOutcome.RETRYABLE_ERROR.value,
    AttemptOutcome.PERMANENT_ERROR.value,
    AttemptOutcome.ABANDONED.value,
)

# The client library appends `_total` to counter names.
EVENTS_RECEIVED = Counter(
    "webhook_events_received", "Ingest requests handled by the ingest route.", ["result"]
)
INGEST_DURATION = Histogram(
    "webhook_ingest_duration_seconds",
    "Seconds the ingest route took, from its first line until the response was decided.",
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
)
DELIVERY_ATTEMPTS = Counter(
    "webhook_delivery_attempts", "Delivery attempts, by the outcome recorded.", ["outcome"]
)
# The largest destination timeout is 30 s, so the buckets stop there.
DELIVERY_DURATION = Histogram(
    "webhook_delivery_duration_seconds",
    "Seconds the destination took to answer, for attempts that sent a request.",
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 20, 30),
)
# Events only: the deliveries and attempts removed by the cascade are not counted.
EVENTS_DELETED = Counter("webhook_events_deleted", "Events deleted by retention.")

# Create every series now: a labelled series only exists after its first use otherwise, and a
# rate cannot be computed from a series that appears out of nowhere.
for _result in INGEST_RESULTS:
    EVENTS_RECEIVED.labels(result=_result)
for _outcome in ATTEMPT_OUTCOMES:
    DELIVERY_ATTEMPTS.labels(outcome=_outcome)


@dataclass
class IngestObservation:
    # `error` is the default: anything that escapes without a decision is a failure of ours.
    result: str = "error"


@contextmanager
def observe_ingest() -> Iterator[IngestObservation]:
    """Count one ingest request with the result set inside the block, and time it.

    In a `finally`, so that a crash is counted too: those are the requests that would otherwise
    vanish from the metrics.
    """
    observation = IngestObservation()
    started = time.perf_counter()
    try:
        yield observation
    finally:
        EVENTS_RECEIVED.labels(result=observation.result).inc()
        INGEST_DURATION.observe(time.perf_counter() - started)


def record_attempt(result: AttemptResult) -> None:
    """Count one attempt whose result was committed.

    The duration is observed only when a request was sent (`duration_ms` is `None` otherwise).
    """
    DELIVERY_ATTEMPTS.labels(outcome=result.outcome.value).inc()
    if result.duration_ms is not None:
        DELIVERY_DURATION.observe(result.duration_ms / 1000)
