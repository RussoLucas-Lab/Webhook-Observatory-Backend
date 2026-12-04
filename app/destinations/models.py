"""Destinations and the routes that link ingest endpoints to them."""

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    LargeBinary,
    SmallInteger,
    String,
    Text,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class DestinationStatus(StrEnum):
    ACTIVE = "active"
    DISABLED = "disabled"


class Destination(Base):
    __tablename__ = "destinations"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    # Immutable: the "same project" rule of routes relies on it.
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id"))
    name: Mapped[str] = mapped_column(String(120))
    url: Mapped[str] = mapped_column(Text)
    status: Mapped[DestinationStatus] = mapped_column(
        # values_callable: store 'active', not the Python member name 'ACTIVE'.
        Enum(
            DestinationStatus,
            name="destination_status",
            values_callable=lambda enum: [member.value for member in enum],
        ),
        server_default=DestinationStatus.ACTIVE.value,
    )
    timeout_ms: Mapped[int] = mapped_column(server_default="10000")
    max_attempts: Mapped[int] = mapped_column(SmallInteger, server_default="5")
    auth_header_name: Mapped[str | None] = mapped_column(String(100))
    # Fernet token. The plaintext is never stored.
    auth_header_value_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    @property
    def has_auth_header(self) -> bool:
        return self.auth_header_value_encrypted is not None

    __table_args__ = (
        CheckConstraint("timeout_ms BETWEEN 1000 AND 30000", name="timeout_ms_range"),
        CheckConstraint("max_attempts BETWEEN 1 AND 10", name="max_attempts_range"),
        CheckConstraint(
            "(auth_header_name IS NULL) = (auth_header_value_encrypted IS NULL)",
            name="auth_header_pair",
        ),
        # Matches the keyset listing query exactly, and indexes the foreign key.
        Index(
            "ix_destinations_project_id_created_at_id",
            project_id,
            created_at.desc(),
            id.desc(),
        ),
    )


class EndpointDestination(Base):
    """A route: events of the endpoint are to be delivered to the destination."""

    __tablename__ = "endpoint_destinations"

    # The composite primary key makes "linked twice" impossible.
    endpoint_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("ingest_endpoints.id"), primary_key=True
    )
    destination_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("destinations.id"), primary_key=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        # Listing an endpoint's destinations, most recently linked first.
        Index(
            "ix_endpoint_destinations_endpoint_id_created_at_destination_id",
            endpoint_id,
            created_at.desc(),
            destination_id.desc(),
        ),
        Index("ix_endpoint_destinations_destination_id", destination_id),
    )
