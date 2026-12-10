"""Aggregate statistics: one read-only SQL statement per request.

A single statement sees one snapshot under `READ COMMITTED`, so the numbers of a response agree
with each other. Plain reads take no row locks, so they never block the worker's claim.

Events are anchored at `received_at`, deliveries at `created_at`, attempts at `started_at`.
"""

from collections.abc import Mapping
from datetime import timedelta
from typing import Any

from sqlalchemy import (
    ColumnElement,
    DateTime,
    Float,
    Interval,
    Select,
    exists,
    func,
    literal,
    literal_column,
    select,
    true,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.deliveries.models import Delivery, DeliveryAttempt, DeliveryStatus
from app.deliveries.schemas import DeliveryStatusCounts
from app.events.models import Event
from app.stats.schemas import (
    BUCKET_STEPS,
    AttemptStats,
    Bucket,
    DeliveryCounts,
    LatencyStats,
    OverviewDeliveries,
    StatsFilters,
    StatsOverview,
    StatsTimeseries,
    StatsWindow,
    TimeseriesBucket,
)

_TIMESTAMPTZ = DateTime(timezone=True)
_UTC = literal_column("'UTC'")


def _event_counts(window: StatsWindow, filters: StatsFilters) -> Select[Any]:
    statement = (
        select(func.count().label("events_received"))
        .select_from(Event)
        .where(Event.received_at >= window.from_, Event.received_at < window.to)
    )
    if filters.endpoint_id is not None:
        statement = statement.where(Event.endpoint_id == filters.endpoint_id)
    if filters.destination_id is not None:
        # Events have no destination: count those routed to it at least once.
        statement = statement.where(
            exists().where(
                Delivery.event_id == Event.id,
                Delivery.destination_id == filters.destination_id,
            )
        )
    return statement


def _delivery_counts(window: StatsWindow, filters: StatsFilters) -> Select[Any]:
    statement = (
        select(
            func.count().label("total"),
            # Generated from the enum: a new status cannot be forgotten here.
            *(
                func.count().filter(Delivery.status == status).label(status.value)
                for status in DeliveryStatus
            ),
        )
        .select_from(Delivery)
        .where(Delivery.created_at >= window.from_, Delivery.created_at < window.to)
    )
    if filters.endpoint_id is not None:
        statement = statement.join(Event, Event.id == Delivery.event_id).where(
            Event.endpoint_id == filters.endpoint_id
        )
    if filters.destination_id is not None:
        statement = statement.where(Delivery.destination_id == filters.destination_id)
    return statement


def _attempt_stats(window: StatsWindow, filters: StatsFilters) -> Select[Any]:
    # `count(col)`, `avg` and `percentile_cont` ignore NULL: only attempts that sent a request.
    duration = DeliveryAttempt.duration_ms
    statement = (
        select(
            func.count().label("attempts_total"),
            func.count().filter(DeliveryAttempt.attempt_number > 1).label("retries"),
            func.count(duration).label("sample_count"),
            func.avg(duration).label("avg_ms"),
            func.percentile_cont(0.95, type_=Float).within_group(duration).label("p95_ms"),
        )
        .select_from(DeliveryAttempt)
        .where(DeliveryAttempt.started_at >= window.from_, DeliveryAttempt.started_at < window.to)
    )
    if filters.endpoint_id is None and filters.destination_id is None:
        return statement
    statement = statement.join(Delivery, Delivery.id == DeliveryAttempt.delivery_id)
    if filters.endpoint_id is not None:
        statement = statement.join(Event, Event.id == Delivery.event_id).where(
            Event.endpoint_id == filters.endpoint_id
        )
    if filters.destination_id is not None:
        statement = statement.where(Delivery.destination_id == filters.destination_id)
    return statement


def _by_status(row: Mapping[Any, Any]) -> DeliveryStatusCounts:
    return DeliveryStatusCounts(**{status.value: row[status.value] for status in DeliveryStatus})


def _one_decimal(value: Any) -> float | None:
    return None if value is None else round(float(value), 1)


async def overview(
    session: AsyncSession, window: StatsWindow, filters: StatsFilters
) -> StatsOverview:
    events = _event_counts(window, filters).subquery("ev")
    deliveries = _delivery_counts(window, filters).subquery("dl")
    attempts = _attempt_stats(window, filters).subquery("att")
    # Each subquery is one aggregate row, so joining on true yields one row.
    statement = (
        select(events, deliveries, attempts)
        .select_from(events)
        .join(deliveries, true())
        .join(attempts, true())
    )
    row = (await session.execute(statement)).mappings().one()

    decided = row["succeeded"] + row["dead_letter"]
    return StatsOverview(
        from_=window.from_,
        to=window.to,
        events_received=row["events_received"],
        deliveries=OverviewDeliveries(
            total=row["total"],
            by_status=_by_status(row),
            success_rate=round(row["succeeded"] / decided, 4) if decided else None,
        ),
        attempts=AttemptStats(
            total=row["attempts_total"],
            retries=row["retries"],
            latency_ms=LatencyStats(
                avg=_one_decimal(row["avg_ms"]),
                p95=_one_decimal(row["p95_ms"]),
                sample_count=row["sample_count"],
            ),
        ),
    )


async def timeseries(
    session: AsyncSession, window: StatsWindow, filters: StatsFilters, bucket: Bucket
) -> StatsTimeseries:
    # Rendered into the SQL, not bound: `GROUP BY` must see the same expression as `SELECT`.
    # Safe because `bucket` is a validated literal.
    unit = literal_column(f"'{bucket}'")

    def truncated(value: Any) -> ColumnElement[Any]:
        return func.date_trunc(unit, value, _UTC, type_=_TIMESTAMPTZ)

    def wall_time(value: Any) -> ColumnElement[Any]:
        return truncated(literal(value, _TIMESTAMPTZ)).op("AT TIME ZONE")(_UTC)

    # Stepped over UTC wall time: stepping a `timestamptz` by a day follows the session time
    # zone's DST rules.
    steps = func.generate_series(
        wall_time(window.from_),
        wall_time(window.to - timedelta(microseconds=1)),
        literal(BUCKET_STEPS[bucket], Interval()),
    ).column_valued("g")
    series = select(
        steps.op("AT TIME ZONE", return_type=_TIMESTAMPTZ)(_UTC).label("bucket_start")
    ).cte("series")

    events = (
        _event_counts(window, filters)
        .add_columns(truncated(Event.received_at).label("b"))
        .group_by(truncated(Event.received_at))
        .cte("ev")
    )
    deliveries = (
        _delivery_counts(window, filters)
        .add_columns(truncated(Delivery.created_at).label("b"))
        .group_by(truncated(Delivery.created_at))
        .cte("dl")
    )

    # A bucket with no rows has no match on the right side: zero, not NULL.
    counts = [
        func.coalesce(column, 0).label(column.name)
        for column in (
            events.c.events_received,
            deliveries.c.total,
            *(deliveries.c[status.value] for status in DeliveryStatus),
        )
    ]
    statement = (
        select(series.c.bucket_start, *counts)
        .select_from(series)
        .outerjoin(events, events.c.b == series.c.bucket_start)
        .outerjoin(deliveries, deliveries.c.b == series.c.bucket_start)
        .order_by(series.c.bucket_start)
    )
    rows = (await session.execute(statement)).mappings().all()

    return StatsTimeseries(
        from_=window.from_,
        to=window.to,
        bucket=bucket,
        buckets=[
            TimeseriesBucket(
                start=row["bucket_start"],
                events_received=row["events_received"],
                deliveries=DeliveryCounts(total=row["total"], by_status=_by_status(row)),
            )
            for row in rows
        ],
    )
