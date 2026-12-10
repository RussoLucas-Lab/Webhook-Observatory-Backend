"""Window, bucket and model rules of the statistics routes, without a database."""

from datetime import UTC, datetime, timedelta, timezone

import pytest
from fastapi.exceptions import RequestValidationError

from app.deliveries.models import DeliveryStatus
from app.stats.schemas import (
    Bucket,
    DeliveryStatusCounts,
    StatsWindow,
    bucket_count,
    stats_window,
    timeseries_bucket,
)

NOON = datetime(2026, 1, 15, 12, tzinfo=UTC)


def at(hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 1, 15, hour, minute, tzinfo=UTC)


def rejected_param(from_: datetime | None, to: datetime | None) -> str:
    with pytest.raises(RequestValidationError) as error:
        stats_window(from_, to)
    [item] = error.value.errors()
    assert item["loc"][0] == "query"
    return item["loc"][1]


def test_default_window_is_the_last_24_hours() -> None:
    before = datetime.now(UTC)
    window = stats_window(None, None)
    assert before <= window.to <= datetime.now(UTC)
    assert window.to - window.from_ == timedelta(hours=24)


def test_only_from_ends_now() -> None:
    start = datetime.now(UTC) - timedelta(hours=2)
    window = stats_window(start, None)
    assert window.from_ == start
    assert window.to >= start + timedelta(hours=2)


def test_only_to_starts_24_hours_before() -> None:
    assert stats_window(None, NOON) == StatsWindow(NOON - timedelta(hours=24), NOON)


def test_offsets_are_converted_to_utc() -> None:
    plus_two = timezone(timedelta(hours=2))
    window = stats_window(at(10).astimezone(plus_two), at(12).astimezone(plus_two))
    assert (window.from_, window.to) == (at(10), at(12))
    assert window.from_.utcoffset() == window.to.utcoffset() == timedelta(0)


@pytest.mark.parametrize("to", [at(10), at(9)])
def test_empty_or_inverted_window_is_rejected(to: datetime) -> None:
    assert rejected_param(at(10), to) == "to"


def test_the_longest_window_is_366_days() -> None:
    start = datetime(2025, 1, 1, tzinfo=UTC)
    assert stats_window(start, start + timedelta(days=366))
    assert rejected_param(start, start + timedelta(days=367)) == "from"


def test_unrepresentable_timestamps_are_rejected() -> None:
    earliest = datetime.min.replace(tzinfo=UTC)
    ahead = datetime.min.replace(tzinfo=timezone(timedelta(hours=2)))
    assert rejected_param(None, earliest) == "to"
    assert rejected_param(ahead, NOON) == "from"
    assert rejected_param(None, ahead) == "to"


@pytest.mark.parametrize(
    ("start", "end", "bucket", "expected"),
    [
        (at(10), at(13), "hour", 3),
        (at(10, 30), at(13, 15), "hour", 4),
        (at(10), at(12), "hour", 2),
        (at(10, 10), at(10, 20), "hour", 1),
        (at(10), at(10) + timedelta(days=2), "day", 3),
        (datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 2, 1, tzinfo=UTC), "hour", 744),
        (datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 2, 1, 1, tzinfo=UTC), "day", 32),
    ],
)
def test_bucket_count(start: datetime, end: datetime, bucket: Bucket, expected: int) -> None:
    assert bucket_count(StatsWindow(start, end), bucket) == expected


def test_more_than_744_buckets_are_rejected() -> None:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    assert timeseries_bucket(StatsWindow(start, start + timedelta(hours=744)), "hour") == "hour"
    with pytest.raises(RequestValidationError) as error:
        timeseries_bucket(StatsWindow(start, start + timedelta(hours=745)), "hour")
    assert error.value.errors()[0]["loc"] == ("query", "bucket")


def test_status_counts_cover_every_delivery_status() -> None:
    assert set(DeliveryStatusCounts.model_fields) == {status.value for status in DeliveryStatus}
