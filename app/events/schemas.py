"""Request and response bodies for events."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Query
from pydantic import AwareDatetime, BaseModel, BeforeValidator, ConfigDict, IPvAnyAddress

from app.deliveries.schemas import DeliveryRead, DeliveryStatusCounts
from app.events.dedup import MAX_EVENT_ID_LENGTH


class IngestAccepted(BaseModel):
    event_id: UUID
    status: Literal["accepted"] = "accepted"
    received_at: datetime


class IngestDuplicate(BaseModel):
    """The request repeated a known event id: these are the stored event's id and time."""

    event_id: UUID
    status: Literal["duplicate"] = "duplicate"
    received_at: datetime


class OverallDeliveryStatus(StrEnum):
    """One value for all of an event's deliveries. The rule is SQL, in `app.events.service`."""

    NO_DELIVERIES = "no_deliveries"
    FAILED = "failed"
    IN_PROGRESS = "in_progress"
    SUCCEEDED = "succeeded"
    CANCELLED = "cancelled"


class DeliverySummary(BaseModel):
    """Counts over every delivery of the event, replays included."""

    total: int
    by_status: DeliveryStatusCounts
    overall_status: OverallDeliveryStatus


class EventSummary(BaseModel):
    """List item: metadata only. Never add the body, headers or query here."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    endpoint_id: UUID
    project_id: UUID
    external_event_id: str | None
    method: str
    content_type: str | None
    body_size: int
    source_ip: IPvAnyAddress | None
    received_at: datetime
    delivery_summary: DeliverySummary


class EventDetail(EventSummary):
    headers: dict[str, str]
    query_params: dict[str, list[str]]
    # Exactly one of the two is set: text when the bytes are UTF-8, Base64 otherwise.
    body: str | None
    body_base64: str | None
    # Oldest first.
    deliveries: list[DeliveryRead]


def _not_a_number(value: object) -> object:
    # Pydantic reads a bare number as a Unix time; the API accepts only ISO 8601.
    if isinstance(value, str):
        try:
            float(value)
        except ValueError:
            return value
        raise ValueError("must be an ISO 8601 timestamp with a UTC offset")
    return value


# Aware: a naive timestamp would be compared using an assumed time zone.
Timestamp = Annotated[AwareDatetime, BeforeValidator(_not_a_number)]


@dataclass(frozen=True)
class EventFilters:
    """Query parameters of the event list, combined with AND."""

    endpoint_id: UUID | None = None
    project_id: UUID | None = None
    # Exact match: "did we receive the provider's `evt_123`?"
    external_event_id: Annotated[
        str | None, Query(min_length=1, max_length=MAX_EVENT_ID_LENGTH)
    ] = None
    # `from` is a Python keyword.
    from_: Annotated[Timestamp | None, Query(alias="from")] = None
    to: Timestamp | None = None
    delivery_status: OverallDeliveryStatus | None = None
