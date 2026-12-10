"""Deliveries (the queue) and their attempts. See `docs/data-model.md` and ADR-0008."""

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class DeliveryStatus(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    RETRY_SCHEDULED = "retry_scheduled"
    SUCCEEDED = "succeeded"
    DEAD_LETTER = "dead_letter"
    CANCELLED = "cancelled"


class AttemptOutcome(StrEnum):
    IN_PROGRESS = "in_progress"
    SUCCESS = "success"
    RETRYABLE_ERROR = "retryable_error"
    PERMANENT_ERROR = "permanent_error"
    ABANDONED = "abandoned"


def _values(enum: type[StrEnum]) -> list[str]:
    # Store 'dead_letter', not the Python member name 'DEAD_LETTER'.
    return [member.value for member in enum]


class Delivery(Base):
    """One event to be sent to one destination. The table is also the job queue (ADR-0001)."""

    __tablename__ = "deliveries"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    # Cascade: deleting an event (retention) removes what was done with it.
    event_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("events.id", ondelete="CASCADE"))
    # No ON DELETE: destinations are disabled, never deleted.
    destination_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("destinations.id"))
    status: Mapped[DeliveryStatus] = mapped_column(
        Enum(DeliveryStatus, name="delivery_status", values_callable=_values),
        server_default=DeliveryStatus.PENDING.value,
    )
    attempt_count: Mapped[int] = mapped_column(SmallInteger, server_default="0")
    # Snapshot of the destination's value when the delivery was created.
    max_attempts: Mapped[int] = mapped_column(SmallInteger)
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error_code: Mapped[str | None] = mapped_column(String(80))
    dead_letter_reason: Mapped[str | None] = mapped_column(String(40))
    is_replay: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("max_attempts BETWEEN 1 AND 10", name="max_attempts_range"),
        CheckConstraint("attempt_count >= 0", name="attempt_count_range"),
        CheckConstraint(
            "(status = 'processing') = (lease_expires_at IS NOT NULL)",
            name="lease_iff_processing",
        ),
        CheckConstraint(
            "(status IN ('succeeded', 'dead_letter', 'cancelled')) = (completed_at IS NOT NULL)",
            name="completed_iff_terminal",
        ),
        CheckConstraint(
            "(status = 'dead_letter') = (dead_letter_reason IS NOT NULL)",
            name="reason_iff_dead_letter",
        ),
        # Claim due work (`retry_scheduled` included now so the index is final).
        Index(
            "ix_deliveries_due",
            next_attempt_at,
            postgresql_where=text("status IN ('pending', 'retry_scheduled')"),
        ),
        # Find expired leases. Only in-flight rows are in it, so every poll stays cheap.
        Index(
            "ix_deliveries_lease_expires_at",
            lease_expires_at,
            postgresql_where=text("status = 'processing'"),
        ),
        # Keyset listings: unfiltered, by event, by destination (which also indexes the FK).
        Index("ix_deliveries_created_at_id", created_at.desc(), id.desc()),
        Index("ix_deliveries_event_id_created_at_id", event_id, created_at.desc(), id.desc()),
        Index(
            "ix_deliveries_destination_id_created_at_id",
            destination_id,
            created_at.desc(),
            id.desc(),
        ),
        # Exactly one automatic delivery per (event, destination). Replays are exempt.
        Index(
            "uq_deliveries_event_id_destination_id",
            event_id,
            destination_id,
            unique=True,
            postgresql_where=text("NOT is_replay"),
        ),
    )


class DeliveryAttempt(Base):
    """One try to send a delivery. Request headers are never stored."""

    __tablename__ = "delivery_attempts"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    delivery_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("deliveries.id", ondelete="CASCADE"))
    attempt_number: Mapped[int] = mapped_column(SmallInteger)
    outcome: Mapped[AttemptOutcome] = mapped_column(
        Enum(AttemptOutcome, name="attempt_outcome", values_callable=_values),
        server_default=AttemptOutcome.IN_PROGRESS.value,
    )
    http_status: Mapped[int | None] = mapped_column(SmallInteger)
    error_code: Mapped[str | None] = mapped_column(String(80))
    error_message: Mapped[str | None] = mapped_column(String(200))
    response_excerpt: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    duration_ms: Mapped[int | None] = mapped_column(Integer)

    __table_args__ = (
        # Also a fence: two workers cannot both record attempt N.
        UniqueConstraint(
            "delivery_id",
            "attempt_number",
            name="uq_delivery_attempts_delivery_id_attempt_number",
        ),
        # Statistics select attempts by time window.
        Index("ix_delivery_attempts_started_at", started_at),
        CheckConstraint("attempt_number >= 1", name="attempt_number_positive"),
        CheckConstraint(
            "(outcome = 'in_progress') = (finished_at IS NULL)",
            name="finished_iff_not_in_progress",
        ),
        CheckConstraint("duration_ms >= 0", name="duration_non_negative"),
        CheckConstraint("char_length(response_excerpt) <= 2048", name="excerpt_length"),
    )
