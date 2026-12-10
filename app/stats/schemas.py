"""Response bodies and query parameters of the statistics routes (spec: delivery-stats)."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal, NoReturn
from uuid import UUID

from fastapi import Depends, Query
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ConfigDict, Field

from app.events.schemas import Timestamp

# Limits that protect the database and the response size, not deployment choices.
MAX_RANGE = timedelta(days=366)
MAX_BUCKETS = 744
DEFAULT_RANGE = timedelta(hours=24)

Bucket = Literal["hour", "day"]
BUCKET_STEPS: dict[Bucket, timedelta] = {"hour": timedelta(hours=1), "day": timedelta(days=1)}


class DeliveryStatusCounts(BaseModel):
    """One required member per `DeliveryStatus` value."""

    pending: int
    processing: int
    retry_scheduled: int
    succeeded: int
    dead_letter: int
    cancelled: int


class DeliveryCounts(BaseModel):
    total: int
    by_status: DeliveryStatusCounts


class OverviewDeliveries(DeliveryCounts):
    # `succeeded / (succeeded + dead_letter)`; null when that denominator is 0.
    success_rate: float | None


class LatencyStats(BaseModel):
    avg: float | None
    p95: float | None
    sample_count: int


class AttemptStats(BaseModel):
    total: int
    retries: int
    latency_ms: LatencyStats


class _Windowed(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    # `from` is a Python keyword.
    from_: datetime = Field(alias="from")
    to: datetime


class StatsOverview(_Windowed):
    events_received: int
    deliveries: OverviewDeliveries
    attempts: AttemptStats


class TimeseriesBucket(BaseModel):
    start: datetime
    events_received: int
    deliveries: DeliveryCounts


class StatsTimeseries(_Windowed):
    bucket: Bucket
    buckets: list[TimeseriesBucket]


def _invalid(param: str, msg: str) -> NoReturn:
    # Fixed messages: the submitted value is never echoed.
    raise RequestValidationError([{"type": "value_error", "loc": ("query", param), "msg": msg}])


@dataclass(frozen=True)
class StatsWindow:
    """The half-open window `[from_, to)`, in UTC."""

    from_: datetime
    to: datetime


def _to_utc(value: datetime, param: str) -> datetime:
    try:
        return value.astimezone(UTC)
    except OverflowError:
        # E.g. year 1 with a positive offset: the UTC instant is not representable.
        _invalid(param, "Timestamp is out of range.")


def stats_window(
    from_: Annotated[Timestamp | None, Query(alias="from")] = None,
    to: Timestamp | None = None,
) -> StatsWindow:
    end = datetime.now(UTC) if to is None else _to_utc(to, "to")
    if from_ is not None:
        start = _to_utc(from_, "from")
    else:
        try:
            start = end - DEFAULT_RANGE
        except OverflowError:
            _invalid("to", "Timestamp is out of range.")
    if start >= end:
        _invalid("to", "Must be later than `from`.")
    if end - start > MAX_RANGE:
        _invalid("from", "The window must not be longer than 366 days.")
    return StatsWindow(start, end)


@dataclass(frozen=True)
class StatsFilters:
    """Combined with AND."""

    endpoint_id: UUID | None = None
    destination_id: UUID | None = None


def _truncate(value: datetime, bucket: Bucket) -> datetime:
    """The UTC bucket start, as SQL `date_trunc(unit, value, 'UTC')` computes it."""
    start = value.replace(minute=0, second=0, microsecond=0)
    return start.replace(hour=0) if bucket == "day" else start


def bucket_count(window: StatsWindow, bucket: Bucket) -> int:
    first = _truncate(window.from_, bucket)
    # The bucket holding the last instant: `to` itself is outside the window.
    last = _truncate(window.to - timedelta(microseconds=1), bucket)
    return (last - first) // BUCKET_STEPS[bucket] + 1


def timeseries_bucket(
    window: Annotated[StatsWindow, Depends(stats_window)], bucket: Bucket = "hour"
) -> Bucket:
    if bucket_count(window, bucket) > MAX_BUCKETS:
        _invalid("bucket", f"The window has more than {MAX_BUCKETS} buckets of this size.")
    return bucket
