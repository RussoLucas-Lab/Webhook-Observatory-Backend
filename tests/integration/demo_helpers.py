"""Setup shared by the demo tests."""

from datetime import datetime

from fastapi import FastAPI
from pydantic import SecretStr

from app.config import Settings
from app.demo.seed import seed

READONLY_KEY = "read-only-key-that-is-long-enough-0123456789"
PUBLIC_BASE_URL = "https://demo.example.com"


def demo_settings(settings: Settings, **changes: object) -> Settings:
    return settings.model_copy(
        update={
            "demo_mode": True,
            "readonly_api_key": SecretStr(READONLY_KEY),
            "public_base_url": PUBLIC_BASE_URL,
            "retention_days": 7,
        }
        | changes
    )


async def run_seed(app: FastAPI, settings: Settings, now: datetime | None = None) -> None:
    async with app.state.sessionmaker() as session:
        await seed(session, settings, now)
