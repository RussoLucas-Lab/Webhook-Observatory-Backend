"""Application settings. The only place that reads the environment."""

from functools import lru_cache
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

_DATABASE_SCHEME = "postgresql+asyncpg://"
_ADMIN_API_KEY_MIN_LENGTH = 32


class ConfigError(RuntimeError):
    """Invalid configuration. The message names the variables, never their values."""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        # .env.example lists settings that later changes will consume.
        extra="ignore",
        # Without this, validation errors print the rejected value, password included.
        hide_input_in_errors=True,
    )

    app_env: Literal["local", "test", "production"] = "local"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    database_url: SecretStr
    test_database_url: SecretStr | None = None
    admin_api_key: SecretStr
    # NoDecode: take the raw string instead of parsing it as JSON.
    cors_origins: Annotated[list[str], NoDecode] = []
    # Externally reachable base URL, used to build ingest URLs.
    public_base_url: str = "http://localhost:8000"
    # Largest accepted ingest request body, in bytes.
    max_ingest_body_bytes: int = Field(default=1_048_576, gt=0)
    health_db_timeout_seconds: float = Field(default=2.0, gt=0)
    worker_poll_interval_seconds: float = Field(default=1.0, gt=0)

    @field_validator("database_url")
    @classmethod
    def _require_asyncpg(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().startswith(_DATABASE_SCHEME):
            raise ValueError(f"must start with {_DATABASE_SCHEME}")
        return value

    @field_validator("admin_api_key")
    @classmethod
    def _require_long_key(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value()) < _ADMIN_API_KEY_MIN_LENGTH:
            raise ValueError(f"must be at least {_ADMIN_API_KEY_MIN_LENGTH} characters long")
        return value

    @field_validator("public_base_url")
    @classmethod
    def _normalise_base_url(cls, value: str) -> str:
        parts = urlsplit(value)
        # `?` and `#` are checked on the raw value: urlsplit drops them when nothing follows.
        if (
            parts.scheme not in ("http", "https")
            or not parts.hostname
            or "@" in parts.netloc
            or "?" in value
            or "#" in value
        ):
            raise ValueError(
                "must be an http(s) URL with a host and no user info, query or fragment"
            )
        return value.rstrip("/")

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        if isinstance(value, str):
            return [origin.strip() for origin in value.split(",") if origin.strip()]
        return value


@lru_cache
def get_settings() -> Settings:
    """Load settings once per process."""
    try:
        return Settings()
    except ValidationError as exc:
        problems = "; ".join(
            f"{str(error['loc'][0]).upper()}: {error['msg']}" for error in exc.errors()
        )
        # `from None` keeps the original error, which holds the raw input, out of tracebacks.
        raise ConfigError(f"Invalid configuration: {problems}") from None
