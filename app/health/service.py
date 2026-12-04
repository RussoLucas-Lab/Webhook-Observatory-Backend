import asyncio
import logging

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

logger = logging.getLogger(__name__)


async def _ping(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        await connection.execute(text("SELECT 1"))


async def check_database(engine: AsyncEngine, timeout_seconds: float) -> bool:
    try:
        async with asyncio.timeout(timeout_seconds):
            await _ping(engine)
    except Exception as exc:
        # Type only: driver messages can contain the host and user.
        logger.warning("health.database_unavailable error=%s", type(exc).__name__)
        return False
    return True
