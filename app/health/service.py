import asyncio
import logging

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

logger = logging.getLogger(__name__)

# asyncio only keeps weak references to tasks: hold the abandoned ones until they finish.
_abandoned: set[asyncio.Task[None]] = set()


async def _ping(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        await connection.execute(text("SELECT 1"))


def _forget(task: asyncio.Task[None]) -> None:
    _abandoned.discard(task)
    if not task.cancelled():
        task.exception()  # Mark as retrieved so asyncio does not log it.


async def check_database(engine: AsyncEngine, timeout_seconds: float) -> bool:
    ping = asyncio.create_task(_ping(engine))
    # Not `asyncio.timeout`: it waits for the cancelled query to clean up, and closing a stuck
    # connection takes about 2 more seconds. `asyncio.wait` returns on time.
    done, _ = await asyncio.wait({ping}, timeout=timeout_seconds)
    if not done:
        ping.cancel()
        _abandoned.add(ping)
        ping.add_done_callback(_forget)
        error: BaseException | None = TimeoutError()
    else:
        error = ping.exception()

    if error is not None:
        # Type only: driver messages can contain the host and user.
        logger.warning("health.database_unavailable", extra={"error_type": type(error).__name__})
        return False
    return True
