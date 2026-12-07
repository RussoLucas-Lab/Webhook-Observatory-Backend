"""Running the real worker loop inside a test."""

import asyncio
from collections.abc import Awaitable, Callable

from fastapi import FastAPI

from app.config import Settings
from app.worker.__main__ import run
from tests.integration.delivery_helpers import fetch


async def unfinished(app: FastAPI) -> int:
    [row] = await fetch(
        app,
        "SELECT count(*) AS n FROM deliveries WHERE status IN ('pending', 'processing') "
        "OR (status = 'retry_scheduled' AND next_attempt_at <= now())",
    )
    return int(row["n"])


async def run_worker(
    settings: Settings,
    done: Callable[[], Awaitable[bool]],
    deadline: float = 10,
) -> None:
    """Run the worker loop in-process until `done()` is true, then stop it like a signal would."""
    stop = asyncio.Event()
    task = asyncio.create_task(run(settings, stop))
    try:
        async with asyncio.timeout(deadline):
            while not await done():  # noqa: ASYNC110  (polling the database)
                await asyncio.sleep(0.02)
    finally:
        stop.set()
        await asyncio.wait_for(task, timeout=15)


async def drain(app: FastAPI, settings: Settings, deadline: float = 10) -> None:
    async def done() -> bool:
        return await unfinished(app) == 0

    await run_worker(settings, done, deadline)
