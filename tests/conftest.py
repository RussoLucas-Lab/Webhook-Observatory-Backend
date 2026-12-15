import asyncio
import io
import json
import logging
import os
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from typing import Any

# `app.main` builds an application at import time, so settings must be loadable before any test
# module imports it. The placeholder points at a closed port: nothing can be touched by accident.
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@127.0.0.1:1/test")
os.environ.setdefault("ADMIN_API_KEY", "test-admin-key-not-a-real-secret-0123456789")
# base64 of "test-only-fake-key-not-a-secret!".
os.environ.setdefault("SECRETS_ENCRYPTION_KEY", "dGVzdC1vbmx5LWZha2Uta2V5LW5vdC1hLXNlY3JldCE=")

import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.engine import make_url

from app import logging_config
from app.config import Settings
from app.db import Base
from app.logging_config import JsonFormatter
from app.main import create_app

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def restore_http_log_levels() -> Iterator[None]:
    """The worker quietens these loggers for the whole process: undo it between tests."""
    loggers = [logging.getLogger(name) for name in ("httpx", "httpcore")]
    levels = [logger.level for logger in loggers]
    yield
    for logger, level in zip(loggers, levels, strict=True):
        logger.setLevel(level)


@pytest.fixture(autouse=True)
def restore_logging() -> Iterator[None]:
    """`create_app` and `configure_logging` change process-wide logging: undo it between tests."""
    root = logging.getLogger()
    uvicorn_loggers = [
        logging.getLogger(name) for name in ("uvicorn", "uvicorn.error", "uvicorn.access")
    ]

    def app_handlers() -> list[logging.Handler]:
        # Only ours: pytest adds and removes its own root handlers around each test phase.
        return [h for h in root.handlers if isinstance(h, logging_config._AppHandler)]

    root_level = root.level
    handlers = app_handlers()
    saved = [(lg, lg.handlers[:], lg.propagate, lg.level) for lg in uvicorn_loggers]
    yield
    root.setLevel(root_level)
    for handler in app_handlers():
        root.removeHandler(handler)
    for handler in handlers:
        root.addHandler(handler)
    for uvicorn_logger, own_handlers, propagate, level in saved:
        uvicorn_logger.handlers[:] = own_handlers
        uvicorn_logger.propagate = propagate
        uvicorn_logger.setLevel(level)


class LogLines:
    """What the JSON output holds. Call it for the parsed records; `text` is the raw output."""

    def __init__(self, buffer: io.StringIO) -> None:
        self._buffer = buffer

    def __call__(self, message: str | None = None) -> list[dict[str, Any]]:
        records = [json.loads(line) for line in self.text.splitlines()]
        return [r for r in records if message is None or r["message"] == message]

    @property
    def text(self) -> str:
        return self._buffer.getvalue()


@pytest.fixture
def log_lines() -> Iterator[Callable[..., LogLines]]:
    """Capture what an operator would read: `lines = log_lines(logging.DEBUG, "worker")`.

    Unlike `caplog` it goes through `JsonFormatter`, so it also sees the bound context. A call
    rather than a ready capture, because `create_app` (in the `app` fixture) sets the root level:
    the level asked for here must be applied after that.
    """
    root = logging.getLogger()
    root_level = root.level
    attached: list[logging.Handler] = []

    def capture(level: int = logging.INFO, service: str = "api") -> LogLines:
        buffer = io.StringIO()
        handler = logging.StreamHandler(buffer)
        handler.setFormatter(JsonFormatter(service))
        handler.setLevel(level)
        root.addHandler(handler)
        attached.append(handler)
        root.setLevel(level)
        return LogLines(buffer)

    yield capture
    for handler in attached:
        root.removeHandler(handler)
    root.setLevel(root_level)


@pytest.fixture(scope="session")
def test_database_url() -> str:
    # Environment only, not `.env`: its `db` host resolves inside Compose but not on the host.
    value = os.environ.get("TEST_DATABASE_URL")
    if not value:
        pytest.skip("TEST_DATABASE_URL is not set: integration tests need PostgreSQL")
    # Tests truncate tables: never let them point at a development database.
    if not (make_url(value).database or "").endswith("_test"):
        pytest.fail("TEST_DATABASE_URL must name a database ending in '_test'", pytrace=False)
    return value


@pytest.fixture(scope="session")
def alembic_config(test_database_url: str) -> Config:
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["database_url"] = test_database_url
    return config


@pytest.fixture(scope="session")
async def migrated_database(alembic_config: Config) -> None:
    # In a thread: env.py calls asyncio.run(), which fails inside a running loop.
    await asyncio.to_thread(command.upgrade, alembic_config, "head")


@pytest.fixture
def settings(test_database_url: str) -> Settings:
    # Explicit values: a developer's `.env` usually allows private destinations.
    return Settings(
        app_env="test",
        database_url=test_database_url,
        allow_private_destinations=False,
        readonly_api_key=None,
        demo_mode=False,
        client_ip_header="",
        allowed_destination_ports="80,443,8080,8443",
        # No test opens a listening port unless it is about the metrics port.
        worker_metrics_port=0,
    )


@pytest.fixture
async def app(settings: Settings, migrated_database: None) -> AsyncIterator[FastAPI]:
    application = create_app(settings)
    # ASGITransport does not run the lifespan, which creates and disposes the engine.
    async with application.router.lifespan_context(application):
        yield application
        await _truncate_all(application)


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        yield http


@pytest.fixture
def auth_headers(settings: Settings) -> dict[str, str]:
    return {"Authorization": f"Bearer {settings.admin_api_key.get_secret_value()}"}


@pytest.fixture
async def admin_client(app: FastAPI, auth_headers: dict[str, str]) -> AsyncIterator[AsyncClient]:
    """A client that sends the admin API key on every request."""
    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport, base_url="http://test", headers=auth_headers
    ) as http:
        yield http


async def _truncate_all(application: FastAPI) -> None:
    """Isolation between tests. A no-op until the first table exists."""
    tables = ", ".join(f'"{table.name}"' for table in Base.metadata.sorted_tables)
    if not tables:
        return
    async with application.state.engine.begin() as connection:
        await connection.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
