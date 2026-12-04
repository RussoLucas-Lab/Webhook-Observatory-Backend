"""Request and response bodies for ingest endpoints."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.endpoints.models import EndpointStatus

EndpointName = Annotated[str, Field(min_length=1, max_length=120)]


class EndpointCreate(BaseModel):
    # The client cannot choose the token or the status.
    model_config = ConfigDict(extra="forbid")

    name: EndpointName


class EndpointUpdate(BaseModel):
    """Partial update: only the members present in the body (`model_fields_set`) are applied."""

    model_config = ConfigDict(extra="forbid")

    name: EndpointName | None = None
    # No "revoked": that is a one-way door with its own action.
    status: Literal["active", "disabled"] | None = None

    @field_validator("name", "status")
    @classmethod
    def _not_null(cls, value: str | None) -> str:
        # Validators skip defaults, so this only fires for an explicit `null`.
        if value is None:
            raise ValueError("must not be null")
        return value


class EndpointRead(BaseModel):
    """Never add the token or its hash here: every route but create returns this."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    project_id: UUID
    name: str
    token_prefix: str
    status: EndpointStatus
    created_at: datetime
    updated_at: datetime
    revoked_at: datetime | None


class EndpointCreated(EndpointRead):
    """The one response that discloses the token."""

    token: str = Field(description="Shown only in this response; it cannot be retrieved later.")
    ingest_url: str = Field(description="URL that webhook senders call. Contains the token.")
