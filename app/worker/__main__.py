"""Worker process: `python -m app.worker`. Claims due deliveries and sends them.

See ADR-0008 (claim and lease) and ADR-0009 (retries and recovery).

Log lines carry ids and codes only: never a URL, header, body, excerpt or exception text from
HTTPX (all of which can hold secrets).
"""

import asyncio
import contextlib
import logging
import signal
import sys

import httpx
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import ConfigError, Settings, get_settings
from app.db import create_engine
from app.deliveries.models import DeliveryStatus
from app.worker.claim import Batch, Job, claim_batch, finish
from app.worker.results import AttemptResult
from app.worker.retry import Decision, decide
from app.worker.sender import build_client, send

logger = logging.getLogger("app.worker")

# At DEBUG they log request lines, URL included.
_QUIET_LOGGERS = ("httpx", "httpcore")


async def _wait_for_stop(stop: asyncio.Event, seconds: float) -> None:
    # Waiting on the event, not sleeping: a stop request wakes the loop at once.
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(stop.wait(), timeout=seconds)


async def _process(
    job: Job,
    sessionmaker: async_sessionmaker[AsyncSession],
    client: httpx.AsyncClient,
    settings: Settings,
) -> None:
    """Send one claimed delivery and record the result. Never raises."""
    try:
        result = await send(client, job, settings)
    except Exception as exc:
        # A bug in our own code. The delivery stays `processing` until its lease expires and is
        # then recovered. The exception type only: its text could hold anything.
        logger.error("delivery.send_failed delivery_id=%s error=%s", job.delivery_id, type(exc))
        return
    # Decided before the transaction opens: it needs no database.
    decision = decide(
        result,
        job.attempt_number,
        job.max_attempts,
        base=settings.retry_base_delay_seconds,
        cap=settings.retry_max_delay_seconds,
    )
    try:
        async with sessionmaker() as session:
            owned = await finish(session, job, result, decision)
    except (SQLAlchemyError, OSError):
        logger.warning("worker.finish_failed delivery_id=%s", job.delivery_id)
        return
    _log_result(job, result, decision, owned)


def _log_result(job: Job, result: AttemptResult, decision: Decision, owned: bool) -> None:
    if not owned:
        logger.warning(
            "delivery.lease_lost delivery_id=%s attempt=%s", job.delivery_id, job.attempt_number
        )
    elif decision.status == DeliveryStatus.SUCCEEDED:
        logger.info(
            "delivery.succeeded delivery_id=%s attempt=%s http_status=%s duration_ms=%s",
            job.delivery_id,
            job.attempt_number,
            result.http_status,
            result.duration_ms,
        )
    elif decision.status == DeliveryStatus.RETRY_SCHEDULED:
        logger.info(
            "delivery.retry_scheduled delivery_id=%s attempt=%s error_code=%s delay_seconds=%.1f",
            job.delivery_id,
            job.attempt_number,
            result.error_code,
            decision.delay_seconds,
        )
    else:
        logger.info(
            "delivery.dead_lettered delivery_id=%s attempt=%s reason=%s error_code=%s",
            job.delivery_id,
            job.attempt_number,
            decision.dead_letter_reason,
            result.error_code,
        )


async def run(settings: Settings, stop: asyncio.Event) -> None:
    for name in _QUIET_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
    logger.info(
        "worker.started poll_interval=%s batch_size=%s",
        settings.worker_poll_interval_seconds,
        settings.worker_batch_size,
    )
    engine = create_engine(settings)
    # expire_on_commit=False: expired attributes would lazy-load outside an await.
    sessionmaker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with build_client(settings) as client:
            while not stop.is_set():
                try:
                    async with sessionmaker() as session:
                        batch = await claim_batch(
                            session, settings.worker_batch_size, settings.lease_seconds
                        )
                except (SQLAlchemyError, OSError):
                    logger.warning("worker.claim_failed")
                    batch = Batch([], [])
                for recovered in batch.recovered:
                    logger.warning(
                        "delivery.lease_expired delivery_id=%s attempt=%s status=%s",
                        recovered.delivery_id,
                        recovered.attempt_number,
                        recovered.status,
                    )
                jobs = batch.jobs
                if jobs:
                    # A batch is one claim followed by all its sends at once. In-flight
                    # attempts finish (and record their result) even after a stop request.
                    await asyncio.gather(
                        *(_process(job, sessionmaker, client, settings) for job in jobs)
                    )
                # A full batch means there is probably more work: claim again at once.
                if len(jobs) < settings.worker_batch_size:
                    await _wait_for_stop(stop, settings.worker_poll_interval_seconds)
    finally:
        await engine.dispose()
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
