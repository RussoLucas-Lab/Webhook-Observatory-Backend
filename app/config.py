"""Application settings. The only place that reads the environment."""

import re
from functools import lru_cache
from typing import Annotated, Literal
from urllib.parse import urlsplit

from cryptography.fernet import Fernet
from pydantic import (
    Field,
    SecretStr,
    ValidationError,
    ValidationInfo,
    field_validator,
)
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

_DATABASE_SCHEME = "postgresql+asyncpg://"
_API_KEY_MIN_LENGTH = 32
_HEADER_NAME_MAX_LENGTH = 100
# RFC 9110 `token`: the characters a header name may hold.
_HEADER_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")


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
    # Optional second key that can only read (ADR-0015). Unset or empty: there is none.
    # Declared after `admin_api_key`, which its validator compares it with.
    readonly_api_key: SecretStr | None = None
    # NoDecode: take the raw string instead of parsing it as JSON.
    cors_origins: Annotated[list[str], NoDecode] = []
    # Externally reachable base URL, used to build ingest URLs.
    public_base_url: str = "http://localhost:8000"
    # Largest accepted ingest request body, in bytes.
    max_ingest_body_bytes: int = Field(default=1_048_576, gt=0)
    # Largest accepted request body everywhere else, in bytes.
    max_request_body_bytes: int = Field(default=65_536, gt=0)
    health_db_timeout_seconds: float = Field(default=2.0, gt=0)
    worker_poll_interval_seconds: float = Field(default=1.0, gt=0)
    # Deliveries a worker claims at once, and so sends concurrently.
    worker_batch_size: int = Field(default=10, ge=1, le=100)
    # Port of the worker's metrics endpoint. `0` turns it off. Not below 1024: the container runs
    # as a non-root user.
    worker_metrics_port: int = 9100
    # Events older than this are deleted by the worker (ADR-0014). `0` turns retention off.
    retention_days: int = 7
    # Wait between the end of one retention sweep and the start of the next.
    retention_interval_seconds: int = Field(default=3600, ge=60, le=86_400)
    # Events deleted per transaction.
    retention_batch_size: int = Field(default=500, ge=1, le=10_000)
    # Longer than the longest attempt: 3 s DNS check + 30 s maximum timeout + margin.
    lease_seconds: int = Field(default=60, ge=45)
    # Wait before the first retry; it doubles with each further failed attempt.
    retry_base_delay_seconds: float = Field(default=5.0, gt=0)
    # Cap of that wait, and of what a destination's `Retry-After` can ask for. `validate_default`:
    # a base above the default cap must be refused too.
    retry_max_delay_seconds: float = Field(default=900.0, le=86_400, validate_default=True)
    # Fernet key for secrets the app must read back, such as destination auth headers (ADR-0005).
    secrets_encryption_key: SecretStr
    # Local development only: lets destinations point at private hosts such as `httpbin`.
    allow_private_destinations: bool = False
    # NoDecode: take the raw string instead of parsing it as JSON.
    allowed_destination_ports: Annotated[frozenset[int], NoDecode] = frozenset(
        {80, 443, 8080, 8443}
    )
    # Public demo (ADR-0016). Declared after `readonly_api_key`, which its validator requires.
    demo_mode: bool = False
    # Header holding the visitor's address behind a proxy. Empty: the TCP peer.
    client_ip_header: str = ""
    # Port the demo launcher (`python -m app.demo`) listens on. Nothing else reads it.
    port: int = Field(default=8000, ge=1, le=65535)

    @field_validator("database_url")
    @classmethod
    def _require_asyncpg(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().startswith(_DATABASE_SCHEME):
            raise ValueError(f"must start with {_DATABASE_SCHEME}")
        return value

    @field_validator("admin_api_key")
    @classmethod
    def _require_long_key(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value()) < _API_KEY_MIN_LENGTH:
            raise ValueError(f"must be at least {_API_KEY_MIN_LENGTH} characters long")
        return value

    @field_validator("readonly_api_key", mode="before")
    @classmethod
    def _empty_means_unset(cls, value: object) -> object:
        return None if value == "" else value

    @field_validator("readonly_api_key")
    @classmethod
    def _require_long_distinct_key(
        cls, value: SecretStr | None, info: ValidationInfo
    ) -> SecretStr | None:
        if value is None:
            return None
        if len(value.get_secret_value()) < _API_KEY_MIN_LENGTH:
            raise ValueError(f"must be at least {_API_KEY_MIN_LENGTH} characters long")
        admin = info.data.get("admin_api_key")
        # Equal keys would mean that publishing this one publishes the admin key.
        if admin is not None and value.get_secret_value() == admin.get_secret_value():
            raise ValueError("must differ from ADMIN_API_KEY")
        return value

    @field_validator("demo_mode")
    @classmethod
    def _require_readonly_key_for_demo(cls, value: bool, info: ValidationInfo) -> bool:
        # Without it, the only key left to share with visitors would be the admin one.
        # Absent from `info.data` means the key itself was rejected, and that is reported.
        if value and "readonly_api_key" in info.data and info.data["readonly_api_key"] is None:
            raise ValueError("requires READONLY_API_KEY")
        return value

    @field_validator("client_ip_header")
    @classmethod
    def _require_header_name(cls, value: str) -> str:
        if value and (len(value) > _HEADER_NAME_MAX_LENGTH or not _HEADER_NAME.fullmatch(value)):
            raise ValueError("must be empty or an HTTP header name of at most 100 characters")
        return value

    @field_validator("secrets_encryption_key")
    @classmethod
    def _require_fernet_key(cls, value: SecretStr) -> SecretStr:
        try:
            Fernet(value.get_secret_value())
        except ValueError:
            # Our own message: the library's might one day include the key.
            raise ValueError("must be a Fernet key (32 URL-safe base64-encoded bytes)") from None
        return value

    # A field validator, not a model validator: the error then carries the variable's name.
    # It relies on `app_env` being declared (and so validated) before this field.
    @field_validator("allow_private_destinations")
    @classmethod
    def _no_private_destinations_in_production(cls, value: bool, info: ValidationInfo) -> bool:
        if value and info.data.get("app_env") == "production":
            raise ValueError("must not be true when APP_ENV is production")
        return value

    # Relies on `retry_base_delay_seconds` being declared (and so validated) before this field.
    @field_validator("retry_max_delay_seconds")
    @classmethod
    def _require_max_not_below_base(cls, value: float, info: ValidationInfo) -> float:
        base = info.data.get("retry_base_delay_seconds")
        if base is not None and value < base:
            raise ValueError("must be at least RETRY_BASE_DELAY_SECONDS")
        return value

    @field_validator("worker_metrics_port")
    @classmethod
    def _require_metrics_port(cls, value: int) -> int:
        if value != 0 and not 1024 <= value <= 65535:
            raise ValueError("must be 0 (disabled) or a port between 1024 and 65535")
        return value

    @field_validator("retention_days")
    @classmethod
    def _require_retention_days(cls, value: int) -> int:
        if value != 0 and not 1 <= value <= 3650:
            raise ValueError("must be 0 (disabled) or between 1 and 3650")
        return value

    @field_validator("allowed_destination_ports", mode="before")
    @classmethod
    def _split_ports(cls, value: object) -> object:
        if isinstance(value, str):
            return [port.strip() for port in value.split(",") if port.strip()]
        return value

    @field_validator("allowed_destination_ports")
    @classmethod
    def _require_port_range(cls, value: frozenset[int]) -> frozenset[int]:
        if not value or not all(1 <= port <= 65535 for port in value):
            raise ValueError("must list ports between 1 and 65535")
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
