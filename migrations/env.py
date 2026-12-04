"""Alembic environment, async version."""

import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

from app.config import get_settings
from app.db import Base
from app.deliveries import models as _deliveries_models  # noqa: F401  (registers the tables)
from app.destinations import models as _destinations_models  # noqa: F401  (registers the table)
from app.endpoints import models as _endpoints_models  # noqa: F401  (registers the table)
from app.events import models as _events_models  # noqa: F401  (registers the table)
from app.projects import models as _projects_models  # noqa: F401  (registers the table)

config = context.config

# Tests (and other programmatic callers) pass the URL in `config.attributes`.
url_override: str | None = config.attributes.get("database_url")

# Only configure logging for the command line: it would replace the caller's handlers.
if url_override is None and config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def database_url() -> str:
    return url_override or get_settings().database_url.get_secret_value()


def run_migrations_offline() -> None:
    context.configure(
        url=database_url(),
        target_metadata=target_metadata,
        compare_type=True,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    engine = create_async_engine(database_url(), poolclass=pool.NullPool)
    # Alembic's API is synchronous: run_sync executes it on the async connection.
    async with engine.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
