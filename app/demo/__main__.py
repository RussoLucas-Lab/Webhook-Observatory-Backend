"""The whole demo in one container: `python -m app.demo` (ADR-0016).

Migrates, seeds, then runs the API and the worker as two processes. The free hosting plan has no
background workers. Everywhere else they stay separate services.
"""

import logging
import signal
import subprocess
import sys
import time
from collections.abc import Sequence

from app.config import ConfigError, Settings, get_settings
from app.logging_config import configure_logging

logger = logging.getLogger("app.demo")

POLL_SECONDS = 0.2
# Longer than the longest delivery attempt, so the worker can record it.
STOP_GRACE_SECONDS = 40.0

Command = Sequence[str]


def preparation_commands() -> list[Command]:
    """Run one after the other before anything listens."""
    return [
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        [sys.executable, "-m", "app.demo.seed"],
    ]


def service_commands(settings: Settings) -> list[Command]:
    api = [
        sys.executable,
        "-m",
        "uvicorn",
        "app.main:app",
        "--host",
        "0.0.0.0",  # noqa: S104  (inside a container, behind the platform's proxy)
        "--port",
        str(settings.port),
        "--no-proxy-headers",
        "--ws",
        "none",
    ]
    return [api, [sys.executable, "-m", "app.worker"]]


def _stop(children: list[subprocess.Popen[bytes]]) -> None:
    for child in children:
        if child.poll() is None:
            child.terminate()
    deadline = time.monotonic() + STOP_GRACE_SECONDS
    for child in children:
        try:
            child.wait(timeout=max(0.0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()


def run(preparation: Sequence[Command], services: Sequence[Command]) -> int:
    """Exit status: 0 only when we were asked to stop."""
    # A flag, not a `threading.Event`: setting one from a signal handler can deadlock a waiter.
    stop_requested: list[int] = []
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda number, _frame: stop_requested.append(number))

    children: list[subprocess.Popen[bytes]] = []
    try:
        for command in preparation:
            if stop_requested:
                return 0
            step = subprocess.Popen(command)  # noqa: S603  (our own fixed commands)
            children = [step]
            while step.poll() is None and not stop_requested:
                time.sleep(POLL_SECONDS)
            if stop_requested:
                return 0
            if step.returncode != 0:
                logger.error("demo.preparation_failed")
                return step.returncode if step.returncode > 0 else 1

        children = []
        for command in services:
            children.append(subprocess.Popen(command))  # noqa: S603
        while not stop_requested and all(child.poll() is None for child in children):
            time.sleep(POLL_SECONDS)
        if stop_requested:
            return 0
        # One died by itself. Stop the other, so the platform restarts both: otherwise the
        # worker could be gone while `/health` stays green.
        logger.error("demo.process_exited")
        return 1
    finally:
        _stop(children)


def main() -> int:
    try:
        settings = get_settings()
    except ConfigError as exc:
        print(exc, file=sys.stderr)
        return 1
    if not settings.demo_mode:
        print("`python -m app.demo` needs DEMO_MODE=true.", file=sys.stderr)
        return 1
    configure_logging(settings, "demo")
    return run(preparation_commands(), service_commands(settings))


if __name__ == "__main__":
    sys.exit(main())
