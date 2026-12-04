import asyncio
import contextlib
from collections.abc import AsyncIterator

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.engine import make_url

from app.config import Settings
from app.main import create_app


class TcpProxy:
    """Forwards to PostgreSQL and can be switched off, like a database going down."""

    def __init__(self, host: str, port: int) -> None:
        self._target = (host, port)
        self._server: asyncio.Server | None = None
        self._writers: set[asyncio.StreamWriter] = set()
        self.port = 0

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", self.port)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self._server is None:
            return
        self._server.close()
        for writer in self._writers:
            writer.close()
        self._writers.clear()
        await self._server.wait_closed()
        self._server = None

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        upstream_reader, upstream_writer = await asyncio.open_connection(*self._target)
        self._writers.update({writer, upstream_writer})
        await asyncio.gather(
            self._pipe(reader, upstream_writer), self._pipe(upstream_reader, writer)
        )

    @staticmethod
    async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with contextlib.suppress(ConnectionError):
            while data := await reader.read(65536):
                writer.write(data)
                await writer.drain()
        writer.close()


@pytest.fixture
async def proxy(test_database_url: str) -> AsyncIterator[TcpProxy]:
    url = make_url(test_database_url)
    tcp_proxy = TcpProxy(url.host or "localhost", url.port or 5432)
    await tcp_proxy.start()
    yield tcp_proxy
    await tcp_proxy.stop()


async def test_reachable_database_returns_ok(client: AsyncClient) -> None:
    response = await client.get("/health")

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert response.json() == {"status": "ok"}


async def test_no_credentials_required(client: AsyncClient) -> None:
    assert "authorization" not in client.headers

    assert (await client.get("/health")).status_code == 200


async def test_migrations_are_applied(app: FastAPI, alembic_config: Config) -> None:
    head = ScriptDirectory.from_config(alembic_config).get_current_head()

    async with app.state.engine.connect() as connection:
        version = await connection.scalar(text("SELECT version_num FROM alembic_version"))

    assert version == head


async def test_recovers_when_database_comes_back(
    proxy: TcpProxy, test_database_url: str, migrated_database: None
) -> None:
    """The app reaches PostgreSQL through a proxy that is stopped and started again.

    The same application and engine are used throughout, so a 200 at the end means the pool
    replaced its dead connection (`pool_pre_ping`) without a restart.
    """
    url = make_url(test_database_url).set(host="127.0.0.1", port=proxy.port)
    settings = Settings(
        app_env="test", database_url=SecretStr(url.render_as_string(hide_password=False))
    )
    app = create_app(settings)

    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            assert (await client.get("/health")).status_code == 200

            await proxy.stop()
            assert (await client.get("/health")).status_code == 503

            await proxy.start()
            assert (await client.get("/health")).status_code == 200
