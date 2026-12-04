"""Database engine, session dependency and declarative base."""

from collections.abc import AsyncIterator

from fastapi import Request
from sqlalchemy import MetaData
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.config import Settings

# Deterministic constraint names end up in migrations and keep downgrades reliable.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


def create_engine(settings: Settings) -> AsyncEngine:
    """One engine per process. It connects lazily, so this works with the database down."""
    return create_async_engine(
        settings.database_url.get_secret_value(),
        # Replace pooled connections that died, e.g. after a database restart.
        pool_pre_ping=True,
        connect_args={"timeout": settings.health_db_timeout_seconds},
        # Keep query parameters (payloads, secrets) out of exception messages and logs.
        hide_parameters=True,
    )


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    """One session per request. No auto-commit: services commit explicitly."""
    async with request.app.state.sessionmaker() as session:
        yield session
