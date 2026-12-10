"""Statistics routes. Mounted under `/api/v1` by `app.api`, which adds authentication."""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.stats import service
from app.stats.schemas import (
    Bucket,
    StatsFilters,
    StatsOverview,
    StatsTimeseries,
    StatsWindow,
    stats_window,
    timeseries_bucket,
)

router = APIRouter(prefix="/stats", tags=["stats"])

Session = Annotated[AsyncSession, Depends(get_session)]
Window = Annotated[StatsWindow, Depends(stats_window)]
Filters = Annotated[StatsFilters, Depends()]


@router.get("/overview", response_model=StatsOverview)
async def get_overview(window: Window, filters: Filters, session: Session) -> StatsOverview:
    """Totals of the window `[from, to)`; the last 24 hours by default."""
    return await service.overview(session, window, filters)


@router.get("/timeseries", response_model=StatsTimeseries)
async def get_timeseries(
    window: Window,
    filters: Filters,
    bucket: Annotated[Bucket, Depends(timeseries_bucket)],
    session: Session,
) -> StatsTimeseries:
    """The window as UTC-aligned, zero-filled buckets."""
    return await service.timeseries(session, window, filters, bucket)
