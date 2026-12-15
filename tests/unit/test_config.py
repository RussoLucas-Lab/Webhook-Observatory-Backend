import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from app.config import ConfigError, Settings, get_settings

ENV_EXAMPLE = Path(__file__).resolve().parents[2] / ".env.example"
VALID_URL = "postgresql+asyncpg://user:hunter2@db:5432/app"
VALID_KEY = "admin-key-that-is-long-enough-0123456789"
FERNET_KEY = Fernet.generate_key().decode()


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Hide the developer's environment variables and `.env` from every test."""
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    monkeypatch.chdir(tmp_path)
    # Valid keys by default, so each test fails only for the reason it is about.
    monkeypatch.setenv("ADMIN_API_KEY", VALID_KEY)
    monkeypatch.setenv("SECRETS_ENCRYPTION_KEY", FERNET_KEY)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_environment_overrides_dotenv(monkeypatch: pytest.MonkeyPatch) -> None:
    Path(".env").write_text(f"DATABASE_URL={VALID_URL}\nLOG_LEVEL=INFO\n")
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")

    assert get_settings().log_level == "DEBUG"


def test_unknown_variables_are_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    Path(".env").write_text(f"DATABASE_URL={VALID_URL}\nWORKER_CONCURRENCY=10\n")
    monkeypatch.setenv("SOME_UNRELATED_VAR", "x")

    get_settings()


def test_missing_database_url_is_reported() -> None:
    with pytest.raises(ConfigError, match="DATABASE_URL"):
        get_settings()


def test_wrong_database_driver_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pw@db:5432/app")

    with pytest.raises(ConfigError, match="DATABASE_URL"):
        get_settings()


def test_invalid_app_env_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", VALID_URL)
    monkeypatch.setenv("APP_ENV", "staging")

    with pytest.raises(ConfigError, match="APP_ENV"):
        get_settings()


def test_defaults_are_applied(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", VALID_URL)

    settings = get_settings()

    assert settings.app_env == "local"
    assert settings.log_level == "INFO"
    assert settings.test_database_url is None
    assert settings.cors_origins == []
    assert settings.worker_poll_interval_seconds == 1.0
    assert settings.health_db_timeout_seconds == 2.0
    assert settings.public_base_url == "http://localhost:8000"
    assert settings.max_ingest_body_bytes == 1_048_576
    assert settings.max_request_body_bytes == 65_536
    assert settings.allow_private_destinations is False
    assert settings.allowed_destination_ports == {80, 443, 8080, 8443}


def test_missing_admin_api_key_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", VALID_URL)
    monkeypatch.delenv("ADMIN_API_KEY")

    with pytest.raises(ConfigError, match="ADMIN_API_KEY"):
        get_settings()


@pytest.mark.parametrize("key", ["short-key-123", "k" * 31])
def test_short_admin_api_key_is_rejected(monkeypatch: pytest.MonkeyPatch, key: str) -> None:
    monkeypatch.setenv("DATABASE_URL", VALID_URL)
    monkeypatch.setenv("ADMIN_API_KEY", key)

    with pytest.raises(ConfigError, match="ADMIN_API_KEY") as error:
        get_settings()

    assert key not in str(error.value)


def test_admin_api_key_of_minimum_length_is_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", VALID_URL)
    monkeypatch.setenv("ADMIN_API_KEY", "k" * 32)

    assert get_settings().admin_api_key.get_secret_value() == "k" * 32


def test_repr_hides_the_admin_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", VALID_URL)

    settings = get_settings()

    assert VALID_KEY not in repr(settings)
    assert VALID_KEY not in str(settings)


def test_cors_origins_are_split_on_commas(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", VALID_URL)
    monkeypatch.setenv("CORS_ORIGINS", "http://localhost:5173, http://localhost:3000,")

    assert get_settings().cors_origins == ["http://localhost:5173", "http://localhost:3000"]


def test_public_base_url_trailing_slash_is_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", VALID_URL)
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://example.com/observatory/")

    assert get_settings().public_base_url == "https://example.com/observatory"


@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.com",
        "localhost:8000",
        "https://",
        "https://user:pw@example.com",
        "https://example.com/?x=1",
        "https://example.com/#top",
        "https://example.com?",
    ],
)
def test_invalid_public_base_url_is_rejected(monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    monkeypatch.setenv("DATABASE_URL", VALID_URL)
    monkeypatch.setenv("PUBLIC_BASE_URL", url)

    with pytest.raises(ConfigError, match="PUBLIC_BASE_URL"):
        get_settings()


@pytest.mark.parametrize("value", ["0", "-1", "1MB"])
def test_invalid_max_ingest_body_bytes_is_rejected(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("DATABASE_URL", VALID_URL)
    monkeypatch.setenv("MAX_INGEST_BODY_BYTES", value)

    with pytest.raises(ConfigError, match="MAX_INGEST_BODY_BYTES"):
        get_settings()


@pytest.mark.parametrize("value", ["0", "-1", "64KB"])
def test_invalid_max_request_body_bytes_is_rejected(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("DATABASE_URL", VALID_URL)
    monkeypatch.setenv("MAX_REQUEST_BODY_BYTES", value)

    with pytest.raises(ConfigError, match="MAX_REQUEST_BODY_BYTES"):
        get_settings()


def test_repr_hides_the_password(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", VALID_URL)
    monkeypatch.setenv("TEST_DATABASE_URL", VALID_URL)

    settings = get_settings()

    assert "hunter2" not in repr(settings)
    assert "hunter2" not in str(settings)


def test_startup_error_hides_the_password(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:hunter2@db:5432/app")

    with pytest.raises(ConfigError) as error:
        get_settings()

    assert "DATABASE_URL" in str(error.value)
    assert "hunter2" not in str(error.value)


def test_validation_error_itself_hides_the_password(monkeypatch: pytest.MonkeyPatch) -> None:
    """Code that builds `Settings()` directly must not leak either."""
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:hunter2@db:5432/app")

    with pytest.raises(ValueError) as error:
        Settings()

    assert "hunter2" not in str(error.value)


def test_missing_encryption_key_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", VALID_URL)
    monkeypatch.delenv("SECRETS_ENCRYPTION_KEY")

    with pytest.raises(ConfigError, match="SECRETS_ENCRYPTION_KEY"):
        get_settings()


@pytest.mark.parametrize("key", ["change-me-fernet-key", "c2hvcnQ=", "ñandú-key"])
def test_invalid_encryption_key_is_rejected(monkeypatch: pytest.MonkeyPatch, key: str) -> None:
    monkeypatch.setenv("DATABASE_URL", VALID_URL)
    monkeypatch.setenv("SECRETS_ENCRYPTION_KEY", key)

    with pytest.raises(ConfigError, match="SECRETS_ENCRYPTION_KEY") as error:
        get_settings()

    assert key not in str(error.value)


def test_repr_hides_the_encryption_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", VALID_URL)

    settings = get_settings()

    assert FERNET_KEY not in repr(settings)
    assert FERNET_KEY not in str(settings)


def test_private_destinations_are_refused_in_production(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", VALID_URL)
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("ALLOW_PRIVATE_DESTINATIONS", "true")

    with pytest.raises(ConfigError, match="ALLOW_PRIVATE_DESTINATIONS"):
        get_settings()


def test_private_destinations_are_allowed_locally(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", VALID_URL)
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("ALLOW_PRIVATE_DESTINATIONS", "true")

    assert get_settings().allow_private_destinations is True


def test_destination_ports_are_split_on_commas(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", VALID_URL)
    monkeypatch.setenv("ALLOWED_DESTINATION_PORTS", "443, 9000")

    assert get_settings().allowed_destination_ports == {443, 9000}


@pytest.mark.parametrize("value", ["0", "70000", "80,http", ""])
def test_invalid_destination_ports_are_rejected(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("DATABASE_URL", VALID_URL)
    monkeypatch.setenv("ALLOWED_DESTINATION_PORTS", value)

    with pytest.raises(ConfigError, match="ALLOWED_DESTINATION_PORTS"):
        get_settings()


def test_example_env_file_loads(monkeypatch: pytest.MonkeyPatch) -> None:
    shutil.copy(ENV_EXAMPLE, ".env")
    monkeypatch.delenv("SECRETS_ENCRYPTION_KEY")

    get_settings()


def test_example_env_file_lists_every_setting() -> None:
    lines = ENV_EXAMPLE.read_text().splitlines()
    listed = {line.split("=", 1)[0] for line in lines if "=" in line}

    assert {name.upper() for name in Settings.model_fields} <= listed


def test_worker_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", VALID_URL)

    settings = get_settings()

    assert settings.worker_batch_size == 10
    assert settings.lease_seconds == 60


@pytest.mark.parametrize("value", ["0", "101", "ten"])
def test_invalid_batch_size_is_rejected(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("DATABASE_URL", VALID_URL)
    monkeypatch.setenv("WORKER_BATCH_SIZE", value)

    with pytest.raises(ConfigError, match="WORKER_BATCH_SIZE"):
        get_settings()


def test_lease_shorter_than_the_longest_attempt_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", VALID_URL)
    monkeypatch.setenv("LEASE_SECONDS", "30")

    with pytest.raises(ConfigError, match="LEASE_SECONDS"):
        get_settings()


def test_custom_worker_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", VALID_URL)
    monkeypatch.setenv("WORKER_BATCH_SIZE", "25")
    monkeypatch.setenv("LEASE_SECONDS", "90")

    settings = get_settings()

    assert settings.worker_batch_size == 25
    assert settings.lease_seconds == 90


def test_retry_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", VALID_URL)

    settings = get_settings()

    assert settings.retry_base_delay_seconds == 5
    assert settings.retry_max_delay_seconds == 900


def test_custom_retry_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", VALID_URL)
    monkeypatch.setenv("RETRY_BASE_DELAY_SECONDS", "0.5")
    monkeypatch.setenv("RETRY_MAX_DELAY_SECONDS", "60")

    settings = get_settings()

    assert settings.retry_base_delay_seconds == 0.5
    assert settings.retry_max_delay_seconds == 60


@pytest.mark.parametrize("value", ["0", "-1", "fast"])
def test_invalid_retry_base_delay_is_rejected(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("DATABASE_URL", VALID_URL)
    monkeypatch.setenv("RETRY_BASE_DELAY_SECONDS", value)

    with pytest.raises(ConfigError, match="RETRY_BASE_DELAY_SECONDS"):
        get_settings()


@pytest.mark.parametrize(
    ("base", "maximum"),
    [
        ("30", "10"),
        ("5", "100000"),
        # Above the default maximum, which is not given.
        ("1000", None),
    ],
)
def test_invalid_retry_max_delay_is_rejected(
    monkeypatch: pytest.MonkeyPatch, base: str, maximum: str | None
) -> None:
    monkeypatch.setenv("DATABASE_URL", VALID_URL)
    monkeypatch.setenv("RETRY_BASE_DELAY_SECONDS", base)
    if maximum is not None:
        monkeypatch.setenv("RETRY_MAX_DELAY_SECONDS", maximum)

    with pytest.raises(ConfigError, match="RETRY_MAX_DELAY_SECONDS"):
        get_settings()


def test_example_env_file_retry_values(monkeypatch: pytest.MonkeyPatch) -> None:
    shutil.copy(ENV_EXAMPLE, ".env")
    monkeypatch.delenv("SECRETS_ENCRYPTION_KEY")

    settings = get_settings()

    assert settings.retry_base_delay_seconds == 5
    assert settings.retry_max_delay_seconds == 900


def test_worker_metrics_port_defaults_to_9100(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", VALID_URL)

    assert get_settings().worker_metrics_port == 9100


@pytest.mark.parametrize("value", ["0", "1024", "9100", "65535"])
def test_valid_worker_metrics_port_is_accepted(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("DATABASE_URL", VALID_URL)
    monkeypatch.setenv("WORKER_METRICS_PORT", value)

    assert get_settings().worker_metrics_port == int(value)


@pytest.mark.parametrize("value", ["80", "1023", "65536", "-1", "metrics"])
def test_invalid_worker_metrics_port_is_rejected(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("DATABASE_URL", VALID_URL)
    monkeypatch.setenv("WORKER_METRICS_PORT", value)

    with pytest.raises(ConfigError, match="WORKER_METRICS_PORT"):
        get_settings()


def test_example_env_file_has_worker_metrics_port(monkeypatch: pytest.MonkeyPatch) -> None:
    assert "WORKER_METRICS_PORT=9100" in ENV_EXAMPLE.read_text().splitlines()
    shutil.copy(ENV_EXAMPLE, ".env")
    monkeypatch.delenv("SECRETS_ENCRYPTION_KEY")

    assert get_settings().worker_metrics_port == 9100


def test_retention_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", VALID_URL)

    settings = get_settings()

    assert settings.retention_days == 7
    assert settings.retention_interval_seconds == 3600
    assert settings.retention_batch_size == 500


@pytest.mark.parametrize(("days", "interval", "batch"), [("0", "3600", "1"), ("30", "60", "10000")])
def test_valid_retention_settings_are_accepted(
    monkeypatch: pytest.MonkeyPatch, days: str, interval: str, batch: str
) -> None:
    monkeypatch.setenv("DATABASE_URL", VALID_URL)
    monkeypatch.setenv("RETENTION_DAYS", days)
    monkeypatch.setenv("RETENTION_INTERVAL_SECONDS", interval)
    monkeypatch.setenv("RETENTION_BATCH_SIZE", batch)

    settings = get_settings()

    assert settings.retention_days == int(days)
    assert settings.retention_interval_seconds == int(interval)
    assert settings.retention_batch_size == int(batch)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        *[("RETENTION_DAYS", value) for value in ("-1", "3651", "week")],
        *[("RETENTION_INTERVAL_SECONDS", value) for value in ("59", "86401", "hourly")],
        *[("RETENTION_BATCH_SIZE", value) for value in ("0", "10001", "many")],
    ],
)
def test_invalid_retention_settings_are_rejected(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv("DATABASE_URL", VALID_URL)
    monkeypatch.setenv(name, value)

    with pytest.raises(ConfigError, match=name):
        get_settings()


def test_example_env_file_has_the_retention_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    lines = ENV_EXAMPLE.read_text().splitlines()
    assert "RETENTION_DAYS=7" in lines
    assert "RETENTION_INTERVAL_SECONDS=3600" in lines
    assert "RETENTION_BATCH_SIZE=500" in lines
    assert not any(line.startswith("DEFAULT_RETENTION_DAYS") for line in lines)
    shutil.copy(ENV_EXAMPLE, ".env")
    monkeypatch.delenv("SECRETS_ENCRYPTION_KEY")

    assert get_settings().retention_days == 7


READONLY_KEY = "readonly-key-that-is-long-enough-0123456789"


@pytest.mark.parametrize("value", [None, ""])
def test_readonly_api_key_is_optional(monkeypatch: pytest.MonkeyPatch, value: str | None) -> None:
    monkeypatch.setenv("DATABASE_URL", VALID_URL)
    if value is not None:
        monkeypatch.setenv("READONLY_API_KEY", value)

    assert get_settings().readonly_api_key is None


@pytest.mark.parametrize("key", ["short-key-123", VALID_KEY])
def test_unsafe_readonly_api_key_is_rejected(monkeypatch: pytest.MonkeyPatch, key: str) -> None:
    """Too short, or equal to the admin key."""
    monkeypatch.setenv("DATABASE_URL", VALID_URL)
    monkeypatch.setenv("READONLY_API_KEY", key)

    with pytest.raises(ConfigError, match="READONLY_API_KEY") as error:
        get_settings()

    assert key not in str(error.value)
    assert VALID_KEY not in str(error.value)


def test_valid_readonly_api_key_is_accepted_and_hidden(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", VALID_URL)
    monkeypatch.setenv("READONLY_API_KEY", READONLY_KEY)

    settings = get_settings()

    assert settings.readonly_api_key is not None
    assert settings.readonly_api_key.get_secret_value() == READONLY_KEY
    assert READONLY_KEY not in repr(settings)
    assert READONLY_KEY not in str(settings)


READONLY_KEY = "read-only-key-that-is-long-enough-0123456789"


def test_demo_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", VALID_URL)

    settings = get_settings()

    assert settings.demo_mode is False
    assert settings.client_ip_header == ""
    assert settings.port == 8000


def test_demo_mode_with_a_read_only_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", VALID_URL)
    monkeypatch.setenv("READONLY_API_KEY", READONLY_KEY)
    monkeypatch.setenv("DEMO_MODE", "true")
    monkeypatch.setenv("CLIENT_IP_HEADER", "CF-Connecting-IP")

    settings = get_settings()

    assert settings.demo_mode is True
    assert settings.client_ip_header == "CF-Connecting-IP"


@pytest.mark.parametrize("readonly", [None, ""])
def test_demo_mode_needs_a_read_only_key(
    monkeypatch: pytest.MonkeyPatch, readonly: str | None
) -> None:
    monkeypatch.setenv("DATABASE_URL", VALID_URL)
    monkeypatch.setenv("DEMO_MODE", "true")
    if readonly is not None:
        monkeypatch.setenv("READONLY_API_KEY", readonly)

    with pytest.raises(ConfigError, match="DEMO_MODE"):
        get_settings()


@pytest.mark.parametrize("name", ["Client IP", "X-IP:", "x" * 101, "X-IP\n"])
def test_invalid_client_ip_header(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    monkeypatch.setenv("DATABASE_URL", VALID_URL)
    monkeypatch.setenv("CLIENT_IP_HEADER", name)

    with pytest.raises(ConfigError, match="CLIENT_IP_HEADER"):
        get_settings()


@pytest.mark.parametrize("port", ["0", "70000", "http"])
def test_invalid_port(monkeypatch: pytest.MonkeyPatch, port: str) -> None:
    monkeypatch.setenv("DATABASE_URL", VALID_URL)
    monkeypatch.setenv("PORT", port)

    with pytest.raises(ConfigError, match="PORT"):
        get_settings()
