import subprocess
import sys

import pytest
from prometheus_client import REGISTRY, generate_latest
from prometheus_client.parser import text_string_to_metric_families

from app.deliveries.models import AttemptOutcome
from app.metrics.definitions import (
    ATTEMPT_OUTCOMES,
    DELIVERY_DURATION,
    INGEST_DURATION,
    INGEST_RESULTS,
    observe_ingest,
    record_attempt,
)
from app.worker.results import AttemptResult


def sample(name: str, **labels: str) -> float:
    value = REGISTRY.get_sample_value(name, labels)
    assert value is not None, f"no sample {name}{labels}"
    return value


def buckets(histogram: object) -> list[float]:
    # `_upper_bounds` ends with `+Inf`, which the spec lists apart.
    return list(histogram._upper_bounds)[:-1]  # type: ignore[attr-defined]


def test_attempt_outcomes_cover_every_recorded_outcome() -> None:
    assert set(ATTEMPT_OUTCOMES) == {o.value for o in AttemptOutcome} - {"in_progress"}


def test_histogram_buckets_are_the_ones_in_the_spec() -> None:
    assert buckets(INGEST_DURATION) == [0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10]
    assert buckets(DELIVERY_DURATION) == [0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 20, 30]


def test_every_series_is_exported_before_any_increment() -> None:
    # Whatever other tests did, a series that exists is exported: this checks they all exist.
    families = {f.name: f for f in text_string_to_metric_families(generate_latest().decode())}

    received = {s.labels["result"] for s in families["webhook_events_received"].samples}
    attempts = {s.labels["outcome"] for s in families["webhook_delivery_attempts"].samples}

    assert received >= set(INGEST_RESULTS)
    assert attempts >= set(ATTEMPT_OUTCOMES)


def test_observe_ingest_counts_the_result_once_and_observes_once() -> None:
    before = sample("webhook_events_received_total", result="duplicate")
    before_count = sample("webhook_ingest_duration_seconds_count")

    with observe_ingest() as obs:
        obs.result = "duplicate"

    assert sample("webhook_events_received_total", result="duplicate") == before + 1
    assert sample("webhook_ingest_duration_seconds_count") == before_count + 1


def test_unhandled_exception_counts_error_and_is_reraised() -> None:
    before = sample("webhook_events_received_total", result="error")
    before_count = sample("webhook_ingest_duration_seconds_count")

    with pytest.raises(RuntimeError), observe_ingest():
        raise RuntimeError

    assert sample("webhook_events_received_total", result="error") == before + 1
    assert sample("webhook_ingest_duration_seconds_count") == before_count + 1


def test_record_attempt_observes_the_duration_when_a_request_was_sent() -> None:
    before = sample("webhook_delivery_attempts_total", outcome="success")
    before_count = sample("webhook_delivery_duration_seconds_count")
    before_sum = sample("webhook_delivery_duration_seconds_sum")

    record_attempt(AttemptResult(outcome=AttemptOutcome.SUCCESS, duration_ms=1500))

    assert sample("webhook_delivery_attempts_total", outcome="success") == before + 1
    assert sample("webhook_delivery_duration_seconds_count") == before_count + 1
    assert sample("webhook_delivery_duration_seconds_sum") == pytest.approx(before_sum + 1.5)


def test_record_attempt_without_duration_counts_but_does_not_observe() -> None:
    before = sample("webhook_delivery_attempts_total", outcome="permanent_error")
    before_count = sample("webhook_delivery_duration_seconds_count")

    record_attempt(AttemptResult(outcome=AttemptOutcome.PERMANENT_ERROR, duration_ms=None))

    assert sample("webhook_delivery_attempts_total", outcome="permanent_error") == before + 1
    assert sample("webhook_delivery_duration_seconds_count") == before_count


def test_deleted_events_counter_starts_at_zero() -> None:
    # A new process: other tests of this one may already have counted deletions.
    code = (
        "from prometheus_client import generate_latest\n"
        "import app.metrics.definitions\n"
        "print(generate_latest().decode())"
    )
    output = subprocess.run(  # noqa: S603  (our own interpreter and code)
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    ).stdout

    assert "# TYPE webhook_events_deleted_total counter" in output.splitlines()
    assert "webhook_events_deleted_total 0.0" in output.splitlines()
