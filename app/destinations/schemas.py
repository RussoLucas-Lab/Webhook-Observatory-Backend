"""Request and response bodies for destinations."""

import unicodedata
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from app.destinations.models import DestinationStatus
from app.url_safety import MAX_URL_LENGTH

DEFAULT_TIMEOUT_MS = 10_000
DEFAULT_MAX_ATTEMPTS = 5
_AUTH_VALUE_MAX_LENGTH = 4096

# Headers the system sets itself: overriding them would break framing or spoof our metadata.
_RESERVED_HEADERS = frozenset(
    {
        "host",
        "content-length",
        "content-type",
        "transfer-encoding",
        "connection",
        "user-agent",
        "idempotency-key",
    }
)
_RESERVED_PREFIX = "x-webhook-observatory-"

DestinationName = Annotated[str, Field(min_length=1, max_length=120)]
# Only the length here. The safety rules need DNS, so the service applies them.
DestinationUrl = Annotated[str, Field(min_length=1, max_length=MAX_URL_LENGTH)]
TimeoutMs = Annotated[int, Field(ge=1000, le=30_000)]
MaxAttempts = Annotated[int, Field(ge=1, le=10)]


class AuthHeaderIn(BaseModel):
    """Name and value travel together, so a half-configured header cannot be expressed."""

    model_config = ConfigDict(extra="forbid")

    # The HTTP token alphabet: no spaces, colons or line breaks.
    name: Annotated[str, Field(max_length=100, pattern=r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")]
    # SecretStr: `repr` and `str` print asterisks, so logging the model cannot leak it.
    value: SecretStr

    @field_validator("name")
    @classmethod
    def _not_reserved(cls, name: str) -> str:
        lowered = name.lower()
        if lowered in _RESERVED_HEADERS or lowered.startswith(_RESERVED_PREFIX):
            raise ValueError("this header is set by the system")
        return name

    @field_validator("value")
    @classmethod
    def _safe_value(cls, value: SecretStr) -> SecretStr:
        plain = value.get_secret_value()
        if not 1 <= len(plain) <= _AUTH_VALUE_MAX_LENGTH:
            raise ValueError(f"must be 1 to {_AUTH_VALUE_MAX_LENGTH} characters long")
        # CR/LF would inject headers. Cs: lone surrogates cannot be encoded.
        if any(unicodedata.category(char) in ("Cc", "Cs") for char in plain):
            raise ValueError("must not contain control characters")
        return value


class DestinationCreate(BaseModel):
    # The client cannot choose the id or the status.
    model_config = ConfigDict(extra="forbid")

    name: DestinationName
    url: DestinationUrl
    timeout_ms: TimeoutMs = DEFAULT_TIMEOUT_MS
    max_attempts: MaxAttempts = DEFAULT_MAX_ATTEMPTS
    auth_header: AuthHeaderIn | None = None


class DestinationUpdate(BaseModel):
    """Partial update: only the members present in the body (`model_fields_set`) are applied."""

    model_config = ConfigDict(extra="forbid")

    name: DestinationName | None = None
    url: DestinationUrl | None = None
    status: Literal["active", "disabled"] | None = None
    timeout_ms: TimeoutMs | None = None
    max_attempts: MaxAttempts | None = None
    # The one member where `null` has a meaning: remove the header.
    auth_header: AuthHeaderIn | None = None

    @field_validator("name", "url", "status", "timeout_ms", "max_attempts")
    @classmethod
    def _not_null[T](cls, value: T | None) -> T:
        # Validators skip defaults, so this only fires for an explicit `null`.
        if value is None:
            raise ValueError("must not be null")
        return value


class DestinationRead(BaseModel):
    """Never add the auth header value here, not even masked or encrypted: it is write-only."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    project_id: UUID
    name: str
    url: str
    status: DestinationStatus
    timeout_ms: int
    max_attempts: int
    auth_header_name: str | None
    has_auth_header: bool
    created_at: datetime
    updated_at: datetime
