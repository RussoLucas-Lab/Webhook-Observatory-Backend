import asyncio
import logging
from collections.abc import Iterator
from pathlib import Path

import pytest

from app.config import Settings, get_settings
from app.worker.__main__ import main, run


@pytest.fixture
def settings() -> Settings:
    return Settings(
        database_url="postgresql+asyncpg://u:p@127.0.0.1:1/db", worker_poll_interval_seconds=60
    )


@pytest.fixture
def no_database_url(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


async def test_starts_and_keeps_running(
    settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="app.worker")
    stop = asyncio.Event()
    task = asyncio.create_task(run(settings, stop))
    await asyncio.sleep(0.3)

    [started] = [r for r in caplog.records if r.getMessage() == "worker.started"]
    assert (started.batch_size, started.poll_interval_seconds) == (10, 60)
    # The database is unreachable: the claim fails, is logged, and the worker keeps running.
    assert "worker.claim_failed" in caplog.text
    assert not task.done()

    stop.set()
    await task


async def test_stop_does_not_wait_for_the_poll_interval(
    settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="app.worker")
    stop = asyncio.Event()
    task = asyncio.create_task(run(settings, stop))
    await asyncio.sleep(0.05)

    stop.set()
    await asyncio.wait_for(task, timeout=1)

    assert "worker.stopping" in caplog.text


def test_missing_database_url_exits_non_zero(
    no_database_url: None, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main() != 0
    assert "DATABASE_URL" in capsys.readouterr().err
