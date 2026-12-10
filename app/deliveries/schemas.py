"""Request and response bodies for deliveries and attempts.

No response holds the destination URL, its auth header or the request headers: those are not stored
with the attempt, so they cannot leak through here.
"""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from app.deliveries.models import AttemptOutcome, DeliveryStatus


class DeliveryStatusCounts(BaseModel):
    """One required member per `DeliveryStatus` value."""

    pending: int
    processing: int
    retry_scheduled: int
    succeeded: int
    dead_letter: int
    cancelled: int


class ReplayCreate(BaseModel):
    """Extra members are rejected: an edited `body` must not be silently ignored."""

    model_config = ConfigDict(extra="forbid")

    destination_id: UUID


class DeliveryRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    event_id: UUID
    destination_id: UUID
    status: DeliveryStatus
    attempt_count: int
    max_attempts: int
    next_attempt_at: datetime
    lease_expires_at: datetime | None
    last_error_code: str | None
    dead_letter_reason: str | None
    is_replay: bool
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None


class AttemptRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    delivery_id: UUID
    attempt_number: int
    outcome: AttemptOutcome
    http_status: int | None
    error_code: str | None
    error_message: str | None
    response_excerpt: str | None
    started_at: datetime
    finished_at: datetime | None
    duration_ms: int | None


class AttemptList(BaseModel):
    """Not paginated: a delivery has at most `max_attempts` (10) attempts."""

    items: list[AttemptRead]


@dataclass(frozen=True)
class DeliveryFilters:
    """Query parameters of the delivery list, combined with AND."""

    event_id: UUID | None = None
    destination_id: UUID | None = None
    status: DeliveryStatus | None = None
