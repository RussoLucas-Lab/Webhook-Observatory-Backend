"""Metrics are process-wide and tests share the process, so assertions are on deltas: take a
snapshot, do something, ask what changed. Nothing resets the registry."""

from prometheus_client import REGISTRY

Series = tuple[str, tuple[tuple[str, str], ...]]


def snapshot() -> dict[Series, float]:
    """Every `webhook_` sample of the default registry, except the `_created` timestamps."""
    values: dict[Series, float] = {}
    for family in REGISTRY.collect():
        for sample in family.samples:
            if sample.name.startswith("webhook_") and not sample.name.endswith("_created"):
                values[(sample.name, tuple(sorted(sample.labels.items())))] = sample.value
    return values


def changes(before: dict[Series, float]) -> dict[Series, float]:
    """What moved since `before`, as `{series: difference}`. Duration sums are left out."""
    now = snapshot()
    return {
        series: value - before.get(series, 0)
        for series, value in now.items()
        if value != before.get(series, 0) and not series[0].endswith("_sum")
    }


class Delta:
    """`with Delta() as delta: ...` then `delta.changes()`: only the counts that moved."""

    def __init__(self) -> None:
        self._before = snapshot()

    def changes(self) -> dict[Series, float]:
        return changes(self._before)

    def of(self, series: Series) -> float:
        return self.changes().get(series, 0)


def received(result: str) -> Series:
    return ("webhook_events_received_total", (("result", result),))


def attempts(outcome: str) -> Series:
    return ("webhook_delivery_attempts_total", (("outcome", outcome),))


INGEST_COUNT: Series = ("webhook_ingest_duration_seconds_count", ())
DELIVERY_COUNT: Series = ("webhook_delivery_duration_seconds_count", ())


def bucket_counts(changed: dict[Series, float], name: str) -> dict[Series, float]:
    return {s: v for s, v in changed.items() if s[0] == f"{name}_bucket"}
