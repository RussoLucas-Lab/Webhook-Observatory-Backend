"""Worker process: `python -m app.worker`. Delivery logic arrives in a later change."""

import asyncio
import contextlib
import logging
import signal
import sys

from app.config import ConfigError, Settings, get_settings

logger = logging.getLogger("app.worker")


async def run(settings: Settings, stop: asyncio.Event) -> None:
    logger.info("worker.started poll_interval=%s", settings.worker_poll_interval_seconds)
    while not stop.is_set():
        # Waiting on the event, not sleeping: a stop request wakes the loop at once.
        # A timeout just means the next iteration; there is nothing to deliver yet.
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=settings.worker_poll_interval_seconds)
    logger.info("worker.stopping")


def _install_signal_handlers(stop: asyncio.Event) -> None:
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(signum, stop.set)
        except NotImplementedError:  # Windows
            signal.signal(signum, lambda *_: loop.call_soon_threadsafe(stop.set))


async def _serve(settings: Settings) -> None:
    stop = asyncio.Event()
    _install_signal_handlers(stop)
    await run(settings, stop)


def main() -> int:
    try:
        settings = get_settings()
    except ConfigError as exc:
        print(exc, file=sys.stderr)
        return 1
    logging.basicConfig(level=settings.log_level)
    asyncio.run(_serve(settings))
    return 0


if __name__ == "__main__":
    sys.exit(main())
