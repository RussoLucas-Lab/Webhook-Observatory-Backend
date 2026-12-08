"""Request and response bodies for ingest endpoints."""

import unicodedata
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    ValidationInfo,
    field_validator,
)

from app.endpoints.models import EndpointStatus
from app.events.redaction import is_sensitive

DEFAULT_SIGNATURE_HEADER = "X-Signature"
_SIGNATURE_SECRET_MAX_LENGTH = 255

EndpointName = Annotated[str, Field(min_length=1, max_length=120)]
# The HTTP token alphabet: no spaces, colons or line breaks.
HeaderName = Annotated[
    str, Field(min_length=1, max_length=100, pattern=r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
]
SignatureHeader = HeaderName


def _not_sensitive(name: str) -> str:
    # The value of this header is stored in clear as the event's `external_event_id`, so it must
    # not be one that event storage redacts.
    if is_sensitive(name):
        raise ValueError("must not be a header whose value is stored redacted")
    return name


EventIdHeader = Annotated[HeaderName, AfterValidator(_not_sensitive)]

# A full signature must never be stored as an event id.
SAME_HEADER_MESSAGE = "event_id_header and signature_header must be different headers"


def same_header(event_id_header: str | None, signature_header: str) -> bool:
    return event_id_header is not None and event_id_header.lower() == signature_header.lower()


def _safe_secret(value: SecretStr) -> SecretStr:
    plain = value.get_secret_value()
    if not 1 <= len(plain) <= _SIGNATURE_SECRET_MAX_LENGTH:
        raise ValueError(f"must be 1 to {_SIGNATURE_SECRET_MAX_LENGTH} characters long")
    # A pasted trailing newline would make every signature fail. Cs: lone surrogates cannot be
    # encoded.
    if any(unicodedata.category(char) in ("Cc", "Cs") for char in plain):
        raise ValueError("must not contain control characters")
    return value


# SecretStr: `repr` and `str` print asterisks, so logging the model cannot leak it.
SignatureSecret = Annotated[SecretStr, AfterValidator(_safe_secret)]


class EndpointCreate(BaseModel):
    # The client cannot choose the token or the status.
    model_config = ConfigDict(extra="forbid")

    name: EndpointName
    signature_secret: SignatureSecret | None = None
    signature_header: SignatureHeader = DEFAULT_SIGNATURE_HEADER
    event_id_header: EventIdHeader | None = None

    # A field validator, not a model one, so that the error points at `event_id_header`.
    # `signature_header` is declared earlier, so it is already in `info.data` (unless invalid).
    @field_validator("event_id_header")
    @classmethod
    def _not_the_signature_header(cls, value: str | None, info: ValidationInfo) -> str | None:
        signature_header = info.data.get("signature_header")
        if signature_header is not None and same_header(value, signature_header):
            raise ValueError(SAME_HEADER_MESSAGE)
        return value


class EndpointUpdate(BaseModel):
    """Partial update: only the members present in the body (`model_fields_set`) are applied."""

    model_config = ConfigDict(extra="forbid")

    name: EndpointName | None = None
    # No "revoked": that is a one-way door with its own action.
    status: Literal["active", "disabled"] | None = None
    signature_header: SignatureHeader | None = None
    # In the two members below `null` has a meaning: remove the secret, stop deduplicating.
    signature_secret: SignatureSecret | None = None
    event_id_header: EventIdHeader | None = None

    @field_validator("name", "status", "signature_header")
    @classmethod
    def _not_null(cls, value: str | None) -> str:
        # Validators skip defaults, so this only fires for an explicit `null`.
        if value is None:
            raise ValueError("must not be null")
        return value


class EndpointRead(BaseModel):
    """Every route but create returns this.

    Never add the token, its hash or the signature secret here, not even masked or encrypted.
    """

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    project_id: UUID
    name: str
    token_prefix: str
    status: EndpointStatus
    signature_header: str
    has_signature_secret: bool
    event_id_header: str | None
    created_at: datetime
    updated_at: datetime
    revoked_at: datetime | None


class EndpointCreated(EndpointRead):
    """The one response that discloses the token."""

    token: str = Field(description="Shown only in this response; it cannot be retrieved later.")
    ingest_url: str = Field(description="URL that webhook senders call. Contains the token.")
