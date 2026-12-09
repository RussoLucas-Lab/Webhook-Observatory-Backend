"""Waiting that a stop request can interrupt, shared by the worker's loops."""

import asyncio
import contextlib


async def wait_for_stop(stop: asyncio.Event, seconds: float) -> None:
    # Waiting on the event, not sleeping: a stop request wakes the loop at once.
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(stop.wait(), timeout=seconds)
