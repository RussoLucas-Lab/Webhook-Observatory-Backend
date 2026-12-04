"""Request and response bodies for projects."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

ProjectName = Annotated[str, Field(min_length=1, max_length=120)]


class ProjectCreate(BaseModel):
    # A misspelled field is an error, not silently ignored.
    model_config = ConfigDict(extra="forbid")

    name: ProjectName
    description: str | None = None


class ProjectUpdate(BaseModel):
    """Partial update: only the members present in the body (`model_fields_set`) are applied."""

    model_config = ConfigDict(extra="forbid")

    name: ProjectName | None = None
    description: str | None = None

    @field_validator("name")
    @classmethod
    def _not_null(cls, value: str | None) -> str:
        # Validators skip defaults, so this only fires for an explicit `"name": null`.
        if value is None:
            raise ValueError("must not be null")
        return value


class ProjectRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    description: str | None
    created_at: datetime
    updated_at: datetime
