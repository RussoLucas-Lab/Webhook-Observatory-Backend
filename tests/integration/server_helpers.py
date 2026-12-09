"""The API served by a real Uvicorn, with what the process writes to stdout and stderr."""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
import uvicorn
from fastapi import FastAPI

from app.config import Settings
from app.main import create_app


class Served:
    def __init__(self, url: str, capsys: pytest.CaptureFixture[str]) -> None:
        self.url = url
        self._capsys = capsys
        self._out = ""
        self._err = ""

    def _read(self) -> None:
        # `readouterr` consumes what it returns, so keep everything seen so far.
        out, err = self._capsys.readouterr()
        self._out += out
        self._err += err

    @property
    def out(self) -> str:
        self._read()
        return self._out

    @property
    def err(self) -> str:
        self._read()
        return self._err

    def records(self) -> list[dict[str, Any]]:
        """Fails if any line on stdout is not a JSON object."""
        return [json.loads(line) for line in self.out.splitlines()]


@asynccontextmanager
async def served_app(
    settings: Settings, capsys: pytest.CaptureFixture[str], **config: Any
) -> AsyncIterator[Served]:
    """Start Uvicorn in the order of a real process: its logging first, then the application.

    A factory is called by Uvicorn after it has configured logging, as an import would be. Pass
    `log_config=None` to skip Uvicorn's own configuration.
    """

    def factory() -> FastAPI:
        return create_app(settings)

    server = uvicorn.Server(
        uvicorn.Config(
            factory,
            factory=True,
            host="127.0.0.1",
            port=0,
            lifespan="on",
            proxy_headers=False,
            ws="none",
            **config,
        )
    )
    task = asyncio.create_task(server.serve())
    try:
        async with asyncio.timeout(10):
            # Uvicorn exposes a flag, not an event, so poll it.
            while not server.started:  # noqa: ASYNC110
                await asyncio.sleep(0.01)
        port = server.servers[0].sockets[0].getsockname()[1]
        yield Served(f"http://127.0.0.1:{port}", capsys)
    finally:
        server.should_exit = True
        await task
