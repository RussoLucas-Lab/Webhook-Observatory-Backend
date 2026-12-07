import asyncio
import logging
import os
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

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

from app.config import Settings
from app.db import Base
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
        allowed_destination_ports="80,443,8080,8443",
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
