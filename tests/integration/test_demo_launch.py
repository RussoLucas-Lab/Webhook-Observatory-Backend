"""`python -m app.demo` as a real process: migrations, seed, API and worker."""

import asyncio
import os
import signal
import socket
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from app.config import Settings
from tests.integration.delivery_helpers import deliveries_of
from tests.integration.demo_helpers import READONLY_KEY

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def demo_env(database_url: str, port: int) -> dict[str, str]:
    return os.environ | {
        "APP_ENV": "test",
        "DATABASE_URL": database_url,
        "DEMO_MODE": "true",
        "READONLY_API_KEY": READONLY_KEY,
        "PORT": str(port),
        "PUBLIC_BASE_URL": f"http://127.0.0.1:{port}",
        "ALLOW_PRIVATE_DESTINATIONS": "true",
        "ALLOWED_DESTINATION_PORTS": str(port),
        "WORKER_METRICS_PORT": "0",
    }


async def test_clean_start_and_graceful_stop(app: FastAPI, settings: Settings) -> None:
    port = free_port()
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "app.demo",
        cwd=ROOT,
        env=demo_env(settings.database_url.get_secret_value(), port),
        stdout=subprocess.DEVNULL,
    )
    try:
        url = f"http://127.0.0.1:{port}"
        async with httpx.AsyncClient(base_url=url, trust_env=False) as client:
            async with asyncio.timeout(30):
                while True:
                    assert process.returncode is None, "the demo exited while starting"
                    try:
                        if (await client.get("/health")).status_code == 200:
                            break
                    except httpx.TransportError:
                        pass
                    await asyncio.sleep(0.1)
            response = await client.post("/demo/webhooks", json={"scenario": "success"})
        assert response.status_code == 202, response.text
        async with asyncio.timeout(15):
            while True:
                [delivery] = await deliveries_of(app, response.json()["event_id"])
                if delivery["status"] == "succeeded":
                    break
                await asyncio.sleep(0.1)

        process.send_signal(signal.SIGTERM)

        assert await asyncio.wait_for(process.wait(), timeout=30) == 0
        async with httpx.AsyncClient(base_url=url, trust_env=False) as client:
            with pytest.raises(httpx.TransportError):
                await client.get("/health")
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


def test_unreachable_database(settings: Settings) -> None:
    port = free_port()
    url = "postgresql+asyncpg://demo:hunter2-password@127.0.0.1:1/demo_test"

    result = subprocess.run(
        [sys.executable, "-m", "app.demo"],
        cwd=ROOT,
        env=demo_env(url, port),
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert result.returncode != 0
    output = result.stdout + result.stderr
    assert "demo.preparation_failed" in output
    assert "Uvicorn running" not in output
    assert "hunter2-password" not in output
