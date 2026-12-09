"""Worker process: `python -m app.worker`. Claims due deliveries and sends them.

See ADR-0008 (claim and lease) and ADR-0009 (retries and recovery).

Log records are event names with ids and codes only: never a URL, header, body, excerpt or
exception text from HTTPX (all of which can hold secrets). Every record of an attempt carries
`delivery_id`, `event_id` and `attempt_number` (see `app.log_context`).
"""

import asyncio
import logging
import signal
import sys
from wsgiref.simple_server import WSGIServer

import httpx
from prometheus_client import start_http_server
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import ConfigError, Settings, get_settings
from app.db import create_engine
from app.deliveries.models import AttemptOutcome, DeliveryStatus
from app.log_context import bind_context
from app.logging_config import configure_logging
from app.metrics.definitions import DELIVERY_ATTEMPTS, record_attempt
from app.worker.claim import Batch, Job, claim_batch, finish
from app.worker.results import AttemptResult
from app.worker.retention import run_retention
from app.worker.retry import Decision, decide
from app.worker.sender import build_client, send
from app.worker.timing import wait_for_stop

logger = logging.getLogger("app.worker")


async def _process(
    job: Job,
    sessionmaker: async_sessionmaker[AsyncSession],
    client: httpx.AsyncClient,
    settings: Settings,
) -> None:
    """Send one claimed delivery and record the result. Never raises."""
    # Bound once for every record of this attempt, whoever writes it. `gather` runs each call in
    # its own task, with its own copy of the context, so concurrent attempts do not mix.
    with bind_context(
        delivery_id=job.delivery_id, event_id=job.event_id, attempt_number=job.attempt_number
    ):
        # Written after the claim committed. For a hung attempt it is the only record there is.
        logger.info("delivery.claimed")
        try:
            result = await send(client, job, settings)
        except Exception as exc:
            # A bug in our own code. The delivery stays `processing` until its lease expires and
            # is then recovered. The exception type only: its text could hold anything.
            logger.error("delivery.send_failed", extra={"error_type": type(exc).__name__})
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
            logger.warning("worker.finish_failed")
            return
        if owned:
            # Only what was committed: the counter then agrees with `delivery_attempts`.
            record_attempt(result)
        _log_result(result, decision, owned)


def _log_result(result: AttemptResult, decision: Decision, owned: bool) -> None:
    """The outcome record. The delivery's ids come from the bound context."""
    if not owned:
        logger.warning("delivery.lease_lost")
    elif decision.status == DeliveryStatus.SUCCEEDED:
        logger.info(
            "delivery.succeeded",
            extra={"http_status": result.http_status, "duration_ms": result.duration_ms},
        )
    elif decision.status == DeliveryStatus.RETRY_SCHEDULED:
        logger.info(
            "delivery.retry_scheduled",
            extra={
                "error_code": result.error_code,
                # `None` (no response received) is left out of the line.
                "http_status": result.http_status,
                "delay_seconds": round(decision.delay_seconds, 1),
            },
        )
    else:
        logger.info(
            "delivery.dead_lettered",
            extra={
                "reason": decision.dead_letter_reason,
                "error_code": result.error_code,
                "http_status": result.http_status,
            },
        )


def _start_metrics_server(settings: Settings) -> WSGIServer | None:
    """Serve the metrics from a daemon thread, so a slow scrape never delays a claim."""
    if not settings.worker_metrics_port:
        return None
    try:
        # All interfaces of the container: Docker's port mapping needs it. There is no
        # authentication; the exposure is decided by `compose.yaml` (loopback on the host).
        server, _thread = start_http_server(
            settings.worker_metrics_port,
            addr="0.0.0.0",  # noqa: S104
        )
    except OSError as exc:
        # Delivering matters more than counting: carry on without metrics.
        logger.warning("worker.metrics_unavailable", extra={"error_type": type(exc).__name__})
        return None
    return server


async def _dispatch_loop(
    settings: Settings,
    sessionmaker: async_sessionmaker[AsyncSession],
    client: httpx.AsyncClient,
    stop: asyncio.Event,
) -> None:
    """Claim, send and record until a stop is requested."""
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
            # Counted by whoever recovers it, whichever worker made the attempt.
            DELIVERY_ATTEMPTS.labels(outcome=AttemptOutcome.ABANDONED.value).inc()
            # Another worker's abandoned attempt: its ids are passed explicitly.
            logger.warning(
                "delivery.lease_expired",
                extra={
                    "delivery_id": recovered.delivery_id,
                    "event_id": recovered.event_id,
                    "attempt_number": recovered.attempt_number,
                    "status": recovered.status,
                },
            )
        jobs = batch.jobs
        if jobs:
            # A batch is one claim followed by all its sends at once. In-flight
            # attempts finish (and record their result) even after a stop request.
            await asyncio.gather(*(_process(job, sessionmaker, client, settings) for job in jobs))
        # A full batch means there is probably more work: claim again at once.
        if len(jobs) < settings.worker_batch_size:
            await wait_for_stop(stop, settings.worker_poll_interval_seconds)


async def run(settings: Settings, stop: asyncio.Event) -> None:
    logger.info(
        "worker.started",
        extra={
            "poll_interval_seconds": settings.worker_poll_interval_seconds,
            "batch_size": settings.worker_batch_size,
        },
    )
    engine = create_engine(settings)
    # expire_on_commit=False: expired attributes would lazy-load outside an await.
    sessionmaker = async_sessionmaker(engine, expire_on_commit=False)
    metrics_server = _start_metrics_server(settings)
    try:
        # Two tasks, so a long sweep never holds up a delivery.
        async with build_client(settings) as client, asyncio.TaskGroup() as tasks:
            tasks.create_task(_dispatch_loop(settings, sessionmaker, client, stop))
            if settings.retention_days:
                tasks.create_task(run_retention(sessionmaker, settings, stop))
            else:
                logger.info("retention.disabled")
    finally:
        await engine.dispose()
        if metrics_server is not None:
            # Frees the port: tests call `run()` several times in one process.
            metrics_server.shutdown()
            metrics_server.server_close()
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
    configure_logging(settings, "worker")
    asyncio.run(_serve(settings))
    return 0


if __name__ == "__main__":
    sys.exit(main())
