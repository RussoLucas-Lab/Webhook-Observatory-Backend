"""Stored webhook requests."""

import uuid
from datetime import datetime
from ipaddress import IPv4Address, IPv6Address
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    LargeBinary,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import INET, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class Event(Base):
    __tablename__ = "events"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    # No ON DELETE: endpoints are revoked, never deleted.
    endpoint_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ingest_endpoints.id"))
    method: Mapped[str] = mapped_column(String(10))
    # `text`: truncating it would break the raw body download.
    content_type: Mapped[str | None] = mapped_column(Text)
    # Exactly the bytes received (ADR-0004).
    raw_body: Mapped[bytes] = mapped_column(LargeBinary)
    body_size: Mapped[int]
    headers: Mapped[dict[str, Any]] = mapped_column(JSONB)
    query_params: Mapped[dict[str, Any]] = mapped_column(JSONB)
    # The driver returns address objects; a string is accepted on insert.
    source_ip: Mapped[IPv4Address | IPv6Address | str | None] = mapped_column(INET)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint("body_size = octet_length(raw_body)", name="body_size_matches"),
        # Keyset listing of one endpoint's events; also indexes the foreign key.
        Index(
            "ix_events_endpoint_id_received_at_id",
            endpoint_id,
            received_at.desc(),
            id.desc(),
        ),
        # Keyset listing without an endpoint filter.
        Index("ix_events_received_at_id", received_at.desc(), id.desc()),
    )
